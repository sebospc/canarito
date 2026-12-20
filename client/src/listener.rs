//! One thread per identity: keeps it logged in and writes every push it gets as one JSON line.

use crate::alert::{decode_alerts, strongest_contour, Alert};
use crate::mcs::{checkin, https_post, now, Connection, Failure, Identity, LoginRefused, CONTROL_CATEGORY, HEARTBEAT_S, TAG_DATA};
use crate::proto::parse;
use crate::s2::distance_km;
use base64::Engine;
use serde_json::{json, Map, Value};
use std::collections::VecDeque;
use std::fs::OpenOptions;
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use crate::pool::Event;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

/// A refused login gets a new identity. More than this a day means something else is wrong.
const NEW_IDENTITIES_PER_DAY: usize = 3;
const SEEN_PAYLOADS: usize = 512;
/// The cloud listener's login that only proves Google's channel works: cities with frequent alerts, and no phone's
/// cells. The sink keeps its alerts away from the phones by this name.
pub const WITNESS: &str = "witness";
/// A refused witness asks for a new identity at most this often.
const WITNESS_IDENTITY_S: f64 = 86400.0;
/// A witness connection that Google closes sooner than this counts as a login that failed.
const WITNESS_STEADY: Duration = Duration::from_secs(60);

pub fn log(message: &str) {
    let seconds = now() as u64;
    let (days, rest) = (seconds / 86400, seconds % 86400);
    // UTC, so no time zone crate.
    let (year, month, day) = crate::sigv4::civil(days as i64);
    println!("{year:04}-{month:02}-{day:02} {:02}:{:02}:{:02}Z {message}", rest / 3600, rest % 3600 / 60, rest % 60);
}

pub fn save_private(path: &Path, content: &Value) -> std::io::Result<()> {
    std::fs::create_dir_all(path.parent().unwrap_or(Path::new(".")))?;
    let temporary = path.with_extension(format!("tmp{}", std::process::id()));
    let mut handle = OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&temporary)?;
    handle.write_all(serde_json::to_string_pretty(content)?.as_bytes())?;
    std::fs::rename(temporary, path)
}

#[derive(Debug, Clone, PartialEq)]
pub struct Place {
    pub name: String,
    pub lat: f64,
    pub lon: f64,
    pub cell: String,
}

/// Everything that happens, one JSON line each, so a run can be compared with a real receptor.
pub struct Evidence {
    pub path: PathBuf,
    lock: Mutex<()>,
}

impl Evidence {
    pub fn new(path: PathBuf) -> std::io::Result<Evidence> {
        std::fs::create_dir_all(path.parent().unwrap_or(Path::new(".")))?;
        Ok(Evidence { path, lock: Mutex::new(()) })
    }

    pub fn write(&self, kind: &str, fields: Value) {
        let mut line = Map::new();
        line.insert("at".into(), json!((now() * 1000.0).round() / 1000.0));
        line.insert("kind".into(), json!(kind));
        if let Value::Object(fields) = fields {
            line.extend(fields);
        }
        let _guard = self.lock.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let written = OpenOptions::new().append(true).create(true).open(&self.path)
            .and_then(|mut handle| writeln!(handle, "{}", Value::Object(line)));
        if let Err(error) = written {
            // The evidence is the product of this run: losing it must be loud.
            log(&format!("cannot write the evidence {}: {error}", self.path.display()));
        }
    }
}

pub struct Listener {
    pub name: String,
    places: Vec<Place>,
    evidence: Arc<Evidence>,
    notify_url: Option<String>,
    identity_path: PathBuf,
    identity: Identity,
    topics: Vec<String>,
    // ponytail: linear scan of 512 hashes per push; a HashSet if pushes ever come by the thousand.
    seen: VecDeque<String>,
    new_identities: VecDeque<f64>,
    /// When Google answered the current session's login.
    pub connected_at: Option<Instant>,
    /// Shared mode: set by the pool to retire this login; the pool hears of logins and closes here.
    stop: Option<Arc<AtomicBool>>,
    events: Option<Sender<Event>>,
}

impl Listener {
    pub fn new(name: &str, places: Vec<Place>, evidence: Arc<Evidence>, notify_url: Option<String>, home: &Path) -> Listener {
        let identity_path = home.join(format!("{name}.identity.json"));
        let identity = Identity::load(&identity_path).unwrap_or_else(|error| {
            log(&format!("{name}: unreadable identity {}, asking for a new one: {error}", identity_path.display()));
            Identity::default()
        });
        let topics = places.iter().map(|place| format!("ea.{}", place.cell)).collect();
        Listener { name: name.into(), places, evidence, notify_url, identity_path, identity, topics,
                   seen: VecDeque::new(), new_identities: VecDeque::new(), connected_at: None, stop: None, events: None }
    }

    /// A login of the shared server: cells with no place names, retired by the pool through `stop`.
    pub fn for_cells(name: &str, cells: &[String], evidence: Arc<Evidence>, home: &Path, stop: Arc<AtomicBool>,
                     events: Sender<Event>) -> Listener {
        let mut listener = Listener::new(name, Vec::new(), evidence, None, home);
        listener.topics = cells.iter().map(|cell| format!("ea.{cell}")).collect();
        listener.stop = Some(stop);
        listener.events = Some(events);
        listener
    }

    /// A place-mode login that `--max-run` retires.
    pub fn stopped_by(mut self, stop: Arc<AtomicBool>) -> Listener {
        self.stop = Some(stop);
        self
    }

    fn stopped(&self) -> bool {
        self.stop.as_ref().is_some_and(|stop| stop.load(Ordering::Relaxed))
    }

    fn tell(&self, event: Event) {
        if let Some(events) = &self.events {
            events.send(event).ok();
        }
    }

    /// The last line this login writes: the server drops its cells, which the replacement's "login" carries.
    pub fn finish(&self) {
        log(&format!("{}: closed", self.name));
        self.evidence.write("closed", json!({"identity": self.name, "topics": self.topics}));
        self.tell(Event::Closed(self.name.clone()));
    }

    fn refresh_identity(&mut self, fresh: bool) -> Result<(), Failure> {
        if fresh {
            let day_ago = now() - 86400.0;
            if self.new_identities.len() == NEW_IDENTITIES_PER_DAY && self.new_identities[0] > day_ago {
                return Err(format!("{NEW_IDENTITIES_PER_DAY} new identities in a day, not asking for another").into());
            }
            if self.new_identities.len() == NEW_IDENTITIES_PER_DAY {
                self.new_identities.pop_front();
            }
            self.new_identities.push_back(now());
            self.identity = Identity::default();
        }
        self.identity = checkin(&self.identity)?;
        save_private(&self.identity_path, &self.identity.to_json())?;
        self.evidence.write("checkin", json!({"identity": self.name, "fresh": if fresh { json!(true) } else { Value::Null },
                                              "interval_s": self.identity.checkin_interval_s}));
        Ok(())
    }

    fn session(&mut self, connection: &mut Connection) -> Result<(), Failure> {
        self.connected_at = None;
        if self.identity.is_empty() || self.identity.checkin_due() {
            self.refresh_identity(false)?;
        }
        *connection = Connection::new(self.identity.clone(), self.topics.clone());
        connection.connect()?;
        self.connected_at = Some(Instant::now());
        log(&format!("{}: logged in, listening to {}", self.name, self.topics.join(", ")));
        self.evidence.write("login", json!({"identity": self.name, "topics": self.topics}));
        self.tell(Event::LoggedIn(self.name.clone()));
        let mut alive_written = Instant::now();
        while !self.stopped() {
            let frame = connection.next_frame()?;
            alive_written = self.note_alive(connection.last_heard, alive_written);
            if let Some((tag, payload)) = frame {
                if tag == TAG_DATA {
                    self.on_data(&payload);
                }
            }
            if self.identity.checkin_due() {
                self.refresh_identity(false)?;
            }
        }
        Ok(())
    }

    /// Runs until stopped, by the shared pool or by `--max-run`; then writes the "closed" line.
    pub fn run(mut self) {
        let mut backoff = 3.0f64;
        while !self.stopped() {
            let started = Instant::now();
            let mut connection = Connection::new(Identity::default(), Vec::new());
            let outcome = self.session(&mut connection);
            connection.close();
            if self.stopped() {
                break;
            }
            if outcome.is_err_and(|failure| !self.goes_on_after(&failure)) {
                // It ends on purpose: without this, LostLine would report a thread that broke.
                self.stop.iter().for_each(|stop| stop.store(true, Ordering::Relaxed));
                break;
            }
            backoff = if started.elapsed() >= Duration::from_secs(60) { 3.0 } else { (backoff * 2.0).min(60.0) };
            let wake = Instant::now() + Duration::from_secs_f64(backoff + jitter(backoff / 2.0));
            while Instant::now() < wake && !self.stopped() {
                thread::sleep(Duration::from_millis(250).min(wake.saturating_duration_since(Instant::now())));
            }
        }
        self.finish();
    }

    /// Whether this login tries again. The witness does only when a connection that held for a minute dropped.
    /// Anything else ends it until the next run, so Google never sees it insist from the address the phones' logins use.
    pub fn goes_on_after(&mut self, failure: &Failure) -> bool {
        let refused = failure.is::<LoginRefused>();
        self.report(if refused { "login_refused" } else { "disconnected" }, failure);
        if self.name == WITNESS {
            if refused && now() - self.identity.last_checkin >= WITNESS_IDENTITY_S {
                self.forget_identity();
            }
            return self.connected_at.is_some_and(|since| since.elapsed() >= WITNESS_STEADY);
        }
        if refused && let Err(failure) = self.refresh_identity(true) {
            self.report("identity_failed", &failure);
        }
        true
    }

    /// The next run finds an empty identity and checks in a new one.
    fn forget_identity(&mut self) {
        self.identity = Identity::default();
        match save_private(&self.identity_path, &self.identity.to_json()) {
            Ok(()) => self.evidence.write("identity_forgotten", json!({"identity": self.name})),
            Err(error) => self.report("identity_failed", &error.into()),
        }
    }

    /// One "alive" line per heartbeat while the server keeps answering, so a reader of the evidence can
    /// tell a live login from a dead process whose last line was a login. 20 s under the heartbeat, as
    /// topic.py: an answer a little early still counts, and a skipped line would leave one heartbeat of
    /// margin under a reader's 300 s.
    pub fn note_alive(&self, last_heard: Option<Instant>, alive_written: Instant) -> Instant {
        match last_heard {
            Some(heard) if heard.saturating_duration_since(alive_written) >= Duration::from_secs(HEARTBEAT_S - 20) => {
                self.evidence.write("alive", json!({"identity": self.name}));
                heard
            }
            _ => alive_written,
        }
    }

    fn report(&self, kind: &str, failure: &Failure) {
        log(&format!("{}: {kind}: {failure}", self.name));
        self.evidence.write(kind, json!({"identity": self.name, "error": failure.to_string()}));
    }

    pub fn on_data(&mut self, payload: &[u8]) {
        let fields = parse(payload);
        let category = fields.text(5);
        if category.as_deref() == Some(CONTROL_CATEGORY) {
            return;
        }
        let raw = fields.bytes(21);
        let app_data: Map<String, Value> = fields.all_bytes(7).map(parse)
            .map(|pair| (pair.text(1).unwrap_or_else(|| "null".into()), json!(pair.text(2))))
            .collect();
        let digest: String = ring::digest::digest(&ring::digest::SHA256, raw.unwrap_or_default()).as_ref()[..8]
            .iter().map(|byte| format!("{byte:02x}")).collect();
        let repeated = self.seen.contains(&digest);
        if !repeated {
            self.seen.push_back(digest.clone());
            if self.seen.len() > SEEN_PAYLOADS {
                self.seen.pop_front();
            }
        }
        // decode_alerts never fails: a payload it cannot read gives no alerts, and the raw bytes stay below.
        let alerts = match raw {
            Some(raw) if !raw.is_empty() && category.as_deref() == Some("com.google.android.gms") => decode_alerts(raw),
            _ => Vec::new(),
        };
        if alerts.is_empty() && category.as_deref() == Some("com.google.android.gms") && raw.is_some_and(|raw| !raw.is_empty()) {
            // A format change must reach the health log, not pass as a quiet push.
            self.report("undecodable", &format!("no alert in a {} byte payload, sha {digest}", raw.unwrap().len()).into());
        }
        let alert_json: Vec<Value> = alerts.iter().map(|alert| {
            let mut object = alert.to_json();
            if alert.kind == "earthquake" {
                object["places"] = json!(self.place_view(alert));
            }
            object
        }).collect();
        // Raw payload always kept: the decoder can be wrong, the bytes cannot.
        let raw_text = raw.filter(|raw| !raw.is_empty() && !repeated)
            .map(|raw| base64::engine::general_purpose::STANDARD.encode(raw));
        self.evidence.write("push", json!({
            "identity": self.name, "sender": fields.text(3), "category": category, "app_data": app_data,
            "persistent_id": fields.text(9), "sha": digest, "repeated": if repeated { json!(true) } else { Value::Null },
            "alerts": alert_json, "raw": raw_text,
        }));
        for alert in &alerts {
            log(&format!("{}: {}{}", self.name, self.describe(alert), if repeated { " (repeated)" } else { "" }));
            if alert.kind == "earthquake" && alert.mode == "live" && !repeated {
                self.notify(alert);
            }
        }
    }

    /// What this alert means at each place we listen for: distance and intensity contour.
    fn place_view(&self, alert: &Alert) -> Vec<Value> {
        let Some((lat, lon)) = alert.quake.as_ref().and_then(|quake| Some((quake.lat?, quake.lon?))) else {
            return Vec::new();
        };
        self.places.iter().map(|place| json!({
            "name": place.name,
            "km": distance_km(place.lat, place.lon, lat, lon).round() as i64,
            "mmi": strongest_contour(alert, place.lat, place.lon),
        })).collect()
    }

    pub fn describe(&self, alert: &Alert) -> String {
        let Some(quake) = &alert.quake else {
            return format!("{} [{}] {}", alert.kind, alert.mode, alert.title.as_ref().map_or("None".into(), |title| format!("'{title}'")));
        };
        let delay = quake.origin.map(|origin| format!(", {:.1} s after origin", now() - origin)).unwrap_or_default();
        let place_text = |value: Option<f64>| value.map_or("?".into(), |value| format!("{value:.2}"));
        let (lat, lon) = (quake.lat.zip(quake.lon)).map_or((0.0, 0.0), |position| position);
        let where_text: Vec<String> = self.places.iter().map(|place| format!(
            "{} {} km, MMI {}", place.name, distance_km(place.lat, place.lon, lat, lon).round() as i64,
            strongest_contour(alert, place.lat, place.lon).unwrap_or("outside"))).collect();
        format!("EARTHQUAKE [{}] M{} at {}, {}{delay}. {}", alert.mode,
                quake.magnitude.map_or("?".into(), |magnitude| format!("{magnitude:?}")),
                place_text(quake.lat), place_text(quake.lon), where_text.join("; "))
    }

    /// Tells a test link, never the family's alert link: this path is not proven yet.
    fn notify(&self, alert: &Alert) {
        let Some(url) = &self.notify_url else { return };
        let body = format!("PRUEBA cliente sin Android (Rust). {}", self.describe(alert));
        if let Err(failure) = https_post(url, &[("Title", "Canarito topic test"), ("Priority", "default")], body.as_bytes()) {
            self.report("notify_failed", &failure);
        }
    }
}

/// Up to `limit` seconds of spread, so identities do not retry in step. Not for anything secret.
fn jitter(limit: f64) -> f64 {
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().subsec_nanos();
    limit * f64::from(nanos % 1000) / 1000.0
}
