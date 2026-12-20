//! Shared-server mode: the listener follows `cells.txt`, which the server rewrites (atomically) as phones come
//! and go. Design: shared-server-design.md §4. Topics only travel in the login packet, so a new cell means a new
//! login, and the rule is make-before-break: no login is closed before its replacement has answered.
//!
//! `Pool` decides and does no I/O, so every rule is tested without a socket; `run_shared` carries it out.

use crate::listener::{log, Evidence, Listener, WITNESS};
use crate::mcs::{checkin, now, Identity};
use crate::s2::{cell_center, distance_km};
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// New cells wait this long so a moving phone's next cells share one login.
pub const BATCH_S: f64 = 60.0;
/// Checked in, not connected: a new cell never waits for a checkin.
pub const SPARES: usize = 2;
/// Apart from the 3 a day after refused logins, which stays in Listener.
pub const REFILL_EVERY_S: f64 = 600.0;
/// A new cell with no listened cell this close is a place nothing covers (a phone landed, or the first
/// phone): it starts at once. Closer ones are the edge of a moving phone's buffer and wait for the batch.
/// ponytail: level-8 cells are 25 to 50 km wide, so neighbours' middles sit within about 75 km. Distance
/// stands in for S2 neighbour arithmetic; port GetAllNeighbors if cells ever get smaller.
pub const COVERED_NEAR_KM: f64 = 100.0;
/// A defrag replacement that has not logged in by then is dropped and the old logins stay. Long enough for a
/// checkin, a login and a few backoffs (the longest is 60 s).
pub const REPLACEMENT_WAIT_S: f64 = 900.0;

#[derive(Debug, Clone, PartialEq)]
pub enum Action {
    /// Log `name` in with these cells; a name with no identity file checks in first.
    Start { name: String, cells: Vec<String> },
    /// Stop `name`; its thread writes the "closed" line and then sends `Event::Closed`.
    Close { name: String },
    /// Check in a new identity for the spare pool.
    Checkin { name: String },
    /// Write an evidence line.
    Note { kind: &'static str, fields: serde_json::Value },
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    LoggedIn(String),
    Closed(String),
    SpareReady(String),
    SpareFailed(String),
    /// The login's thread failed to start or ended without being asked to: nobody listens to its cells.
    Lost(String),
}

#[derive(Debug, Clone)]
struct Login {
    cells: BTreeSet<String>,
    up: bool,
}

pub struct Pool {
    per_identity: usize,
    defrag_hour: u64,
    desired: BTreeSet<String>,
    /// cells.txt was read at least once, so an empty `desired` means no phones.
    cells_known: bool,
    logins: BTreeMap<String, Login>,
    pub spares: VecDeque<String>,
    pending: BTreeSet<String>,
    pending_since: Option<f64>,
    urgent: bool,
    /// Defrag in flight: these close once every name in `replacements` has answered.
    retiring: Vec<String>,
    replacements: BTreeSet<String>,
    retiring_since: f64,
    refilling: bool,
    last_refill: Option<f64>,
    last_defrag_day: Option<u64>,
    next_number: u64,
}

impl Pool {
    /// `identities`: names already checked in on disk, reused before any new checkin.
    pub fn new(per_identity: usize, defrag_hour: u64, identities: Vec<String>, next_number: u64) -> Pool {
        Pool { per_identity: per_identity.max(1), defrag_hour, desired: BTreeSet::new(), cells_known: false, logins: BTreeMap::new(),
               spares: identities.into(), pending: BTreeSet::new(), pending_since: None, urgent: false,
               retiring: Vec::new(), replacements: BTreeSet::new(), retiring_since: 0.0, refilling: false, last_refill: None,
               last_defrag_day: None, next_number }
    }

    /// The cells logins are listening to, or will once they answer.
    pub fn covered(&self) -> BTreeSet<String> {
        self.logins.values().flat_map(|login| login.cells.iter().cloned()).collect()
    }

    /// Every cell a phone needs is on a login that answered; true with no phones. The witness waits for this.
    pub fn settled(&self) -> bool {
        self.cells_known && self.pending.is_empty() && self.logins.values().all(|login| login.up)
    }

    fn take_identity(&mut self) -> String {
        self.spares.pop_front().unwrap_or_else(|| {
            self.next_number += 1;
            format!("id{}", self.next_number)
        })
    }

    fn start(&mut self, cells: Vec<String>) -> (String, Action) {
        let name = self.take_identity();
        self.logins.insert(name.clone(), Login { cells: cells.iter().cloned().collect(), up: false });
        (name.clone(), Action::Start { name, cells })
    }

    fn near_coverage(cell: &str, covered: &BTreeSet<String>) -> bool {
        let Some((lat, lon)) = cell_center(cell) else { return false };
        covered.iter().filter_map(|known| cell_center(known))
            .any(|(known_lat, known_lon)| distance_km(lat, lon, known_lat, known_lon) <= COVERED_NEAR_KM)
    }

    /// The server wrote a new cells.txt.
    pub fn set_cells(&mut self, desired: BTreeSet<String>, now: f64) -> Vec<Action> {
        let covered = self.covered();
        self.pending.retain(|cell| desired.contains(cell));
        let added: Vec<String> = desired.iter().filter(|cell| !covered.contains(*cell) && !self.pending.contains(*cell))
            .cloned().collect();
        if !added.is_empty() {
            self.urgent |= added.iter().any(|cell| !Pool::near_coverage(cell, &covered));
            self.pending_since.get_or_insert(now);
            self.pending.extend(added);
        }
        if self.pending.is_empty() {
            self.pending_since = None;
        }
        // Cells that left stay on their login until the defrag: dropping one would mean a new login now.
        self.desired = desired;
        self.cells_known = true;
        self.tick(now)
    }

    pub fn tick(&mut self, now: f64) -> Vec<Action> {
        let mut actions = Vec::new();
        let batch_due = self.pending_since.is_some_and(|since| now - since >= BATCH_S);
        if !self.pending.is_empty() && (self.urgent || batch_due) {
            let cells: Vec<String> = std::mem::take(&mut self.pending).into_iter().collect();
            for group in cells.chunks(self.per_identity) {
                actions.push(self.start(group.to_vec()).1);
            }
            self.pending_since = None;
            self.urgent = false;
        }
        let hour = (now as u64 / 3600) % 24;
        let day = now as u64 / 86400;
        if !self.retiring.is_empty() && now - self.retiring_since >= REPLACEMENT_WAIT_S {
            let silent: Vec<&String> = self.replacements.iter().filter(|name| !self.logins[*name].up).collect();
            let reason = format!("{silent:?} did not log in within {REPLACEMENT_WAIT_S} s");
            actions.extend(self.give_up_defrag(&reason));
        }
        if hour == self.defrag_hour && self.last_defrag_day != Some(day) && self.retiring.is_empty() {
            self.last_defrag_day = Some(day);
            actions.extend(self.defrag(now));
        }
        let refill_due = self.last_refill.is_none_or(|last| now - last >= REFILL_EVERY_S);
        if self.spares.len() < SPARES && !self.refilling && refill_due {
            self.refilling = true;
            self.last_refill = Some(now);
            self.next_number += 1;
            actions.push(Action::Checkin { name: format!("id{}", self.next_number) });
        }
        actions
    }

    /// Packs the cells into full identities. Full logins with no stale cell stay as they are; the rest are
    /// replaced, and the old ones close only when every replacement answered.
    pub fn defrag(&mut self, now: f64) -> Vec<Action> {
        if !self.retiring.is_empty() {
            return Vec::new();
        }
        let keep: Vec<String> = self.logins.iter()
            .filter(|(_, login)| login.cells.len() == self.per_identity && login.cells.is_subset(&self.desired))
            .map(|(name, _)| name.clone()).collect();
        let kept: BTreeSet<String> = keep.iter().flat_map(|name| self.logins[name].cells.iter().cloned()).collect();
        let others: Vec<String> = self.logins.keys().filter(|name| !keep.contains(name)).cloned().collect();
        let rest: Vec<String> = self.desired.difference(&kept).cloned().collect();
        let groups: Vec<Vec<String>> = rest.chunks(self.per_identity).map(<[String]>::to_vec).collect();
        let stale = others.iter().any(|name| !self.logins[name].cells.is_subset(&self.desired));
        if others.len() <= groups.len() && !stale {
            return Vec::new();
        }
        // The pending cells go into the packed logins too.
        self.pending.clear();
        self.pending_since = None;
        self.urgent = false;
        let mut actions = Vec::new();
        for group in groups {
            let (name, action) = self.start(group);
            self.replacements.insert(name);
            actions.push(action);
        }
        self.retiring = others;
        self.retiring_since = now;
        actions.extend(self.close_retired());
        actions
    }

    fn close_retired(&mut self) -> Vec<Action> {
        if self.retiring.is_empty() || !self.replacements.iter().all(|name| self.logins.get(name).is_some_and(|login| login.up)) {
            return Vec::new();
        }
        self.replacements.clear();
        std::mem::take(&mut self.retiring).into_iter().map(|name| {
            self.logins.remove(&name);
            Action::Close { name }
        }).collect()
    }

    /// Old logins stay and the replacements close: the cells are heard as before, only not packed until tomorrow.
    fn give_up_defrag(&mut self, reason: &str) -> Vec<Action> {
        self.retiring.clear();
        let mut actions = vec![Action::Note { kind: "defrag_skipped", fields: json!({"reason": reason}) }];
        for name in std::mem::take(&mut self.replacements) {
            if self.logins.remove(&name).is_some() {
                actions.push(Action::Close { name });
            }
        }
        // The defrag had taken the pending cells into the replacements.
        self.queue_unheard();
        actions
    }

    /// Wanted cells no login has: they start at the next tick, without the batch wait.
    fn queue_unheard(&mut self) {
        let covered = self.covered();
        let unheard: Vec<String> = self.desired.iter().filter(|cell| !covered.contains(*cell)).cloned().collect();
        if !unheard.is_empty() {
            self.pending.extend(unheard);
            self.urgent = true;
        }
    }

    pub fn on_event(&mut self, event: Event) -> Vec<Action> {
        match event {
            Event::LoggedIn(name) => {
                if let Some(login) = self.logins.get_mut(&name) {
                    login.up = true;
                }
                self.close_retired()
            }
            // Never a spare: a phone's login under this name would have its alerts dropped by the sink.
            Event::Closed(name) if name == WITNESS => Vec::new(),
            // Its thread is gone, so the identity is free again: no checkin needed to reuse it.
            Event::Closed(name) => {
                self.spares.push_back(name);
                Vec::new()
            }
            Event::SpareReady(name) => {
                self.refilling = false;
                self.spares.push_back(name);
                Vec::new()
            }
            Event::SpareFailed(_) => {
                self.refilling = false;
                Vec::new()
            }
            // The identity is not reused: whatever broke the line may be about it.
            Event::Lost(name) => {
                if self.logins.remove(&name).is_none() {
                    return Vec::new();
                }
                self.retiring.retain(|old| *old != name);
                let actions = if self.replacements.contains(&name) {
                    self.give_up_defrag(&format!("{name} was lost"))
                } else {
                    // Every old login it would replace is gone: the replacements are plain logins now.
                    if self.retiring.is_empty() {
                        self.replacements.clear();
                    }
                    self.close_retired()
                };
                self.queue_unheard();
                actions
            }
        }
    }
}

/// Lives as long as a login's thread. A thread that ends while nobody asked it to stop (a failed spawn, or a
/// panic unwinding in tests and debug builds) leaves its cells unheard: say so where the watcher sees it, and
/// tell the pool to give the cells to another login. Release builds abort on a panic instead, and systemd
/// starts the whole listener again.
pub struct LostLine {
    pub name: String,
    pub cells: Vec<String>,
    pub stop: Arc<AtomicBool>,
    pub evidence: Arc<Evidence>,
    pub events: Sender<Event>,
}

impl Drop for LostLine {
    fn drop(&mut self) {
        if self.stop.load(Ordering::Relaxed) {
            return;
        }
        let why = if std::thread::panicking() { "the listener thread panicked" } else { "the listener thread did not start" };
        log(&format!("{}: identity_failed: {why}", self.name));
        self.evidence.write("identity_failed", json!({"identity": self.name, "error": format!("LostLine: {why}")}));
        // Same as a closed login for the shared server: these cells are not heard here any more.
        let topics: Vec<String> = self.cells.iter().map(|cell| format!("ea.{cell}")).collect();
        self.evidence.write("closed", json!({"identity": self.name, "topics": topics}));
        self.events.send(Event::Lost(self.name.clone())).ok();
    }
}

/// cells.txt, one token per line. `changed` gives the set only when the text differs from the last read.
pub struct CellsFile {
    pub path: PathBuf,
    last: Option<Result<String, String>>,
}

impl CellsFile {
    pub fn new(path: PathBuf) -> CellsFile {
        CellsFile { path, last: None }
    }

    pub fn changed(&mut self) -> Option<Result<BTreeSet<String>, String>> {
        let read = std::fs::read_to_string(&self.path).map_err(|error| format!("{}: {error}", self.path.display()));
        if self.last.as_ref() == Some(&read) {
            return None;
        }
        self.last = Some(read.clone());
        Some(read.map(|text| text.lines().map(str::trim).filter(|line| !line.is_empty()).map(String::from).collect()))
    }
}

/// Identity files already in the folder, oldest number first, and the highest number used.
fn known_identities(home: &Path) -> (Vec<String>, u64) {
    let mut numbers: Vec<u64> = std::fs::read_dir(home).into_iter().flatten().flatten()
        .filter_map(|entry| entry.file_name().to_str()?.strip_prefix("id")?.strip_suffix(".identity.json")?.parse().ok())
        .collect();
    numbers.sort_unstable();
    let highest = numbers.last().copied().unwrap_or(0);
    (numbers.into_iter().map(|number| format!("id{number}")).collect(), highest)
}

/// Runs until `stop_at` or `stop_now` (the Lambda lost its lease), or for ever without either; then retires every
/// login and waits for its "closed" line until `exit_at`. `witness`: the cells of the witness login, empty for none. It
/// starts once, when every phone's cell is heard.
#[allow(clippy::too_many_arguments)]
pub fn run_shared(cells_path: PathBuf, per_identity: usize, defrag_hour: u64, home: &Path, evidence: Arc<Evidence>,
                  stop_at: Option<Instant>, exit_at: Option<Instant>, stop_now: Arc<AtomicBool>, mut witness: Vec<String>) {
    let (identities, highest) = known_identities(home);
    let mut pool = Pool::new(per_identity, defrag_hour, identities, highest);
    let mut cells = CellsFile::new(cells_path);
    let (events, inbox) = channel();
    let mut stops: BTreeMap<String, Arc<AtomicBool>> = BTreeMap::new();
    log(&format!("following {}, {per_identity} cells a login", cells.path.display()));
    while stop_at.is_none_or(|stop_at| Instant::now() < stop_at) && !stop_now.load(Ordering::Relaxed) {
        let mut actions = Vec::new();
        match cells.changed() {
            Some(Ok(desired)) => {
                evidence.write("cells", json!({"count": desired.len()}));
                actions.extend(pool.set_cells(desired, now()));
            }
            // The logins keep what they have: a missing file must not empty the listener.
            Some(Err(error)) => {
                log(&format!("cells_failed: {error}"));
                evidence.write("cells_failed", json!({"error": error}));
            }
            None => {}
        }
        let first = match inbox.recv_timeout(Duration::from_secs(1)) {
            Ok(event) => Some(event),
            Err(RecvTimeoutError::Timeout) => None,
            Err(RecvTimeoutError::Disconnected) => unreachable!("run_shared holds a sender"),
        };
        for event in first.into_iter().chain(std::iter::from_fn(|| inbox.try_recv().ok())) {
            // A line that ended on its own has nothing left to stop at the end of the run.
            if let Event::Closed(name) | Event::Lost(name) = &event {
                stops.remove(name);
            }
            actions.extend(pool.on_event(event));
        }
        actions.extend(pool.tick(now()));
        if !witness.is_empty() && pool.settled() {
            actions.push(Action::Start { name: WITNESS.into(), cells: std::mem::take(&mut witness) });
        }
        for action in actions {
            carry_out(action, home, &evidence, &events, &mut stops);
        }
    }
    for stop in stops.values() {
        stop.store(true, Ordering::Relaxed);
    }
    let unclosed = wait_closed(&inbox, stops.into_keys().collect(), exit_at.unwrap_or_else(Instant::now));
    log(&format!("max_run: stopped, {} logins did not close in time", unclosed.len()));
    evidence.write("max_run", json!({"unclosed": unclosed}));
}

/// The logins in `running` that have not said Closed or Lost by `until`.
pub fn wait_closed(inbox: &Receiver<Event>, mut running: BTreeSet<String>, until: Instant) -> Vec<String> {
    while !running.is_empty() {
        match inbox.recv_timeout(until.saturating_duration_since(Instant::now())) {
            Ok(Event::Closed(name) | Event::Lost(name)) => {
                running.remove(&name);
            }
            Ok(_) => {}
            Err(_) => break,
        }
    }
    running.into_iter().collect()
}

fn carry_out(action: Action, home: &Path, evidence: &Arc<Evidence>, events: &Sender<Event>,
             stops: &mut BTreeMap<String, Arc<AtomicBool>>) {
    match action {
        Action::Start { name, cells } => {
            let stop = Arc::new(AtomicBool::new(false));
            stops.insert(name.clone(), stop.clone());
            let listener = Listener::for_cells(&name, &cells, evidence.clone(), home, stop.clone(), events.clone());
            let watch = LostLine { name: name.clone(), cells, stop, evidence: evidence.clone(), events: events.clone() };
            let spawned = std::thread::Builder::new().name(name.clone()).spawn(move || {
                let _watch = watch;
                listener.run();
            });
            // A failed spawn drops the closure, and with it the watch, which reports the line.
            if spawned.is_err() {
                stops.remove(&name);
            }
        }
        Action::Note { kind, fields } => {
            log(&format!("{kind}: {fields}"));
            evidence.write(kind, fields);
        }
        Action::Close { name } => {
            if let Some(stop) = stops.remove(&name) {
                stop.store(true, Ordering::Relaxed);
            }
        }
        Action::Checkin { name } => {
            let path = home.join(format!("{name}.identity.json"));
            let (evidence, events) = (evidence.clone(), events.clone());
            std::thread::spawn(move || {
                let outcome = checkin(&Identity::default())
                    .and_then(|identity| Ok(crate::listener::save_private(&path, &identity.to_json())?));
                match outcome {
                    Ok(()) => {
                        evidence.write("checkin", json!({"identity": name, "spare": true}));
                        events.send(Event::SpareReady(name)).ok();
                    }
                    Err(failure) => {
                        log(&format!("{name}: spare_failed: {failure}"));
                        evidence.write("spare_failed", json!({"identity": name, "error": failure.to_string()}));
                        events.send(Event::SpareFailed(name)).ok();
                    }
                }
            });
        }
    }
}
