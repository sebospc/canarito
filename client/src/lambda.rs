//! The listener as the `canarito-listener` Lambda (serverless-design.md §1, §2, §5). The binary is the function's
//! `bootstrap`: with AWS_LAMBDA_RUNTIME_API set and no arguments it reads invocations from the Runtime API. Each
//! one is a run of the shared mode on one identity set, ending before the invocation's deadline:
//!   1. take the set's lease, so one set never runs twice (two clients on one identity make Google drop one);
//!   2. write cells.txt from the CELL rows and the identity files from the ID#<set> rows;
//!   3. run `pool::run_shared` as on the PC, while the sink turns evidence lines into LOGIN, LOGINLOG, ALERT and
//!      ID rows, refreshes the lease and re-reads the cells every minute;
//!   4. release the lease and answer the invocation.
//!
//! Environment: CANARITO_TABLE (required), AWS_REGION and the role's credentials (Lambda sets them),
//! CANARITO_DYNAMODB_URL (a local DynamoDB, for tests).
//! The event, from the tick: {"set": "A", "admin": "https://ntfy.sh/..."}. The set is 1 to 16 letters or digits.
//! The admin link is a secret (SSM SecureString, design §14): the tick reads it and hands it over in the event,
//! so this function needs no SSM call and no secret in its environment. It is never logged.

use crate::dynamo::{Condition, Dynamo, Item, Table};
use crate::listener::{log, save_private, Evidence, WITNESS};
use crate::mcs::{http, https_post, now, Failure, Result};
use crate::sigv4::{civil, Credentials};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Logins stop this long before the deadline and the process waits for their "closed" lines until EXIT_BEFORE.
/// The last 15 s are for the sink's last writes, the lease and the answer: a Lambda at its deadline is killed.
const STOP_BEFORE: Duration = Duration::from_secs(45);
const EXIT_BEFORE: Duration = Duration::from_secs(15);
/// The lease's `heard` and the cells: how often the sink refreshes them.
const REFRESH_EVERY: Duration = Duration::from_secs(if cfg!(test) { 1 } else { 60 });
/// A lease whose `heard` is older than this is free: its run died (design §1, "The lease").
const LEASE_STALE_S: f64 = 180.0;
/// LOGIN rows outlive a run that died by this much (design §2), LOGINLOG and ALERT rows by REFERENCE_WINDOW_S.
const LOGIN_TTL_S: f64 = 3600.0;
const REFERENCE_WINDOW_S: f64 = 2.0 * 86400.0;
/// shared.py: the kinds that put a login down, a crisis push counts for the canary within CANARY_WAIT_S of a login.
const DOWN_KINDS: [&str; 3] = ["disconnected", "login_refused", "identity_failed"];
const CRISIS_KINDS: [&str; 2] = ["sos_alert", "public_alert"];
const CANARY_WAIT_S: f64 = 60.0;
/// A running crisis comes again at every login: one proof an hour is enough.
const PROVEN_EVERY_S: f64 = 3600.0;
/// Evidence kinds the admin hears of, once each per run.
const NOTICE_KINDS: [&str; 5] = ["login_refused", "identity_failed", "spare_failed", "cells_failed", "undecodable"];
const RUNTIME: &str = "2018-06-01/runtime";
const TOPICS_PER_IDENTITY: usize = 50;

pub struct Invocation {
    pub request_id: String,
    pub deadline_ms: u64,
    pub event: Value,
}

/// Blocks until the Runtime API has an invocation.
pub fn next_invocation(api: &str) -> Result<Invocation> {
    let answer = http("GET", &format!("http://{api}/{RUNTIME}/invocation/next"), &[], b"", None)?;
    if answer.status != 200 {
        return Err(format!("runtime API answered {}", answer.status_line).into());
    }
    let request_id = answer.header("lambda-runtime-aws-request-id").filter(|id| !id.is_empty())
        .ok_or("runtime API: no request id")?.to_string();
    let deadline_ms = answer.header("lambda-runtime-deadline-ms").and_then(|value| value.parse().ok())
        .ok_or("runtime API: no deadline")?;
    Ok(Invocation { request_id, deadline_ms, event: serde_json::from_slice(&answer.body).unwrap_or(Value::Null) })
}

fn post(api: &str, path: &str, body: &Value) -> Result<()> {
    let answer = http("POST", &format!("http://{api}/{RUNTIME}/{path}"), &[("Content-Type", "application/json")],
                      body.to_string().as_bytes(), Some(Duration::from_secs(10)))?;
    if !(200..300).contains(&answer.status) {
        return Err(format!("runtime API {path}: {}", answer.status_line).into());
    }
    Ok(())
}

fn error_body(error: &Failure) -> Value {
    json!({"errorMessage": error.to_string(), "errorType": "Canarito.Listener"})
}

/// The function's main loop. Returns only when the Runtime API is gone or the setup is wrong.
pub fn run() -> std::process::ExitCode {
    let Ok(api) = std::env::var("AWS_LAMBDA_RUNTIME_API") else {
        eprintln!("AWS_LAMBDA_RUNTIME_API is not set: not inside a Lambda");
        return std::process::ExitCode::FAILURE;
    };
    let setup = (|| -> Result<Dynamo> {
        let table = std::env::var("CANARITO_TABLE").map_err(|_| "CANARITO_TABLE is not set")?;
        let region = std::env::var("AWS_REGION").map_err(|_| "AWS_REGION is not set")?;
        let credentials = Credentials::from_env().ok_or("no AWS credentials in the environment")?;
        let endpoint = std::env::var("CANARITO_DYNAMODB_URL").ok();
        Ok(Dynamo::new(table, region, endpoint, credentials))
    })();
    let table = match setup {
        Ok(setup) => setup,
        Err(error) => {
            log(&format!("init failed: {error}"));
            post(&api, "init/error", &error_body(&error)).ok();
            return std::process::ExitCode::FAILURE;
        }
    };
    let table: Arc<dyn Table> = Arc::new(table);
    let base = std::env::var_os("CANARITO_HOME").map_or_else(|| PathBuf::from("/tmp/canarito"), PathBuf::from).join("topic-rust");
    loop {
        let invocation = match next_invocation(&api) {
            Ok(invocation) => invocation,
            Err(error) => {
                log(&format!("runtime API: {error}"));
                return std::process::ExitCode::FAILURE;
            }
        };
        let id = invocation.request_id.clone();
        let admin = admin_link(&invocation.event);
        let outcome = invoke(&table, &base, &invocation);
        let sent = match &outcome {
            Ok(result) => post(&api, &format!("invocation/{id}/response"), result),
            Err(error) => {
                log(&format!("run failed: {error}"));
                notify(admin.as_deref(), &format!("Canarito listener: a run failed: {error}"));
                post(&api, &format!("invocation/{id}/error"), &error_body(error))
            }
        };
        if let Err(error) = sent {
            log(&format!("runtime API: {error}"));
        }
    }
}

/// One line for deploy/daily.py: fixed codes and numbers only, as a whole JSON line, so without `log`'s time.
fn metric(kind: &str, fields: Value) {
    println!("{}", metric_line(kind, fields));
}

pub fn metric_line(kind: &str, fields: Value) -> Value {
    let mut line = json!({"canarito": "metric", "kind": kind});
    if let (Value::Object(line), Value::Object(fields)) = (&mut line, fields) {
        line.extend(fields);
    }
    line
}

/// Posts to the admin link. A failure here has nowhere else to go but the log, where the Errors alarm is not;
/// it is logged and the run goes on.
pub fn notify(admin: Option<&str>, text: &str) {
    let Some(url) = admin else { return };
    if let Err(error) = https_post(url, &[("Title", "Canarito server"), ("Priority", "high")], text.as_bytes()) {
        log(&format!("admin notice failed: {error}"));
    }
}

fn set_name(event: &Value) -> Result<String> {
    let set = event.get("set").and_then(Value::as_str).unwrap_or("A");
    let valid = !set.is_empty() && set.len() <= 16 && set.chars().all(|character| character.is_ascii_alphanumeric());
    valid.then(|| set.to_string()).ok_or_else(|| format!("not an identity set name: {set}").into())
}

/// The admin link from the event, if it is an https link.
pub fn admin_link(event: &Value) -> Option<String> {
    event.get("admin").and_then(Value::as_str).filter(|url| url.starts_with("https://")).map(String::from)
}

/// One run. `base` holds one folder per set.
pub fn invoke(table: &Arc<dyn Table>, base: &Path, invocation: &Invocation) -> Result<Value> {
    let admin = admin_link(&invocation.event);
    let admin = admin.as_deref();
    let set = set_name(&invocation.event)?;
    let run_id = invocation.request_id.clone();
    let started = now();
    let deadline_s = invocation.deadline_ms as f64 / 1000.0;
    let left = Duration::from_secs_f64((deadline_s - started).max(0.0));
    if left < STOP_BEFORE + Duration::from_secs(30) {
        return Err(format!("only {} s left before the deadline", left.as_secs()).into());
    }
    let lease = |heard: f64| -> Item {
        json!({"pk": "LEASE", "sk": set, "run_id": run_id, "started": started, "heard": heard, "expires": deadline_s})
            .as_object().cloned().unwrap_or_default()
    };
    if !table.put(&lease(started), Some(&Condition::LeaseFree { now: started, stale_before: started - LEASE_STALE_S }))? {
        log(&format!("set {set}: lease taken, this run ends"));
        notify(admin, &format!("Canarito listener: set {set} is already running, a second start ended at once"));
        return Ok(json!({"set": set, "lease": "taken"}));
    }
    log(&format!("set {set}: lease taken by run {run_id}, {} s to the deadline", left.as_secs()));
    metric("run_start", json!({"set": set}));
    let outcome = listen(table, admin, base, &set, &run_id, started, left, &lease);
    let code = match &outcome {
        Ok(result) if result["lease_lost"] == true => "lease_lost",
        Ok(_) => "ended",
        Err(_) => "failed",
    };
    metric("run_end", json!({"set": set, "code": code, "age_s": (now() - started).round(), "planned_s": left.as_secs()}));
    // The lease goes whatever happened: the tick then starts the next run without waiting for it to go stale.
    if let Err(error) = table.delete("LEASE", &set, Some(&Condition::RunIs(run_id.clone()))) {
        log(&format!("set {set}: lease not released: {error}"));
    }
    outcome
}

#[allow(clippy::too_many_arguments)]
fn listen(table: &Arc<dyn Table>, admin: Option<&str>, base: &Path, set: &str, run_id: &str, started: f64,
          left: Duration, lease: &dyn Fn(f64) -> Item) -> Result<Value> {
    let home = base.join(set);
    // A warm sandbox keeps /tmp: an earlier run's files would hide what the table says now.
    if home.exists() {
        std::fs::remove_dir_all(&home)?;
    }
    std::fs::create_dir_all(&home)?;
    let cells_path = home.join("cells.txt");
    let cells = write_cells(table.as_ref(), &cells_path, started, None)?;
    let identities = load_identities(table.as_ref(), set, &home)?;
    let (witness, switch_error) = match witness_cells(table.as_ref()) {
        Ok(witness) => (witness, None),
        Err(error) => (Vec::new(), Some(format!("no witness in this run, its switch could not be read: {error}"))),
    };
    log(&format!("set {set}: {} cells, {identities} identities from the table, {} witness cells", cells.len(), witness.len()));
    let evidence = Arc::new(Evidence::new(home.join("evidence.jsonl"))?);
    let start = Instant::now();
    let stop = Arc::new(AtomicBool::new(false));
    let done = Arc::new(AtomicBool::new(false));
    let lease_row = lease(started);
    let sink = {
        let (table, admin, home, set, run_id) = (table.clone(), admin.map(String::from), home.clone(), set.to_string(), run_id.to_string());
        let (stop, done, evidence_path) = (stop.clone(), done.clone(), evidence.path.clone());
        let mut lease_row = lease_row;
        std::thread::Builder::new().name("sink".into()).spawn(move || {
            let mut sink = Sink::new(&set);
            let mut reader = LineReader::new(evidence_path);
            // From here, so a slow admin link never holds up the phones' logins.
            let mut pending: Vec<Write> = switch_error.and_then(|error| sink.notice("witness switch", &error)).into_iter().collect();
            let mut last_refresh = Instant::now();
            let mut cells = cells;
            loop {
                let finishing = done.load(Ordering::Relaxed);
                for line in reader.lines() {
                    pending.extend(sink.see(&line));
                }
                pending = carry_out(table.as_ref(), admin.as_deref(), &home, &set, &mut sink, pending, finishing);
                if finishing {
                    break;
                }
                if last_refresh.elapsed() >= REFRESH_EVERY {
                    last_refresh = Instant::now();
                    lease_row.insert("heard".into(), json!(now()));
                    match table.put(&lease_row, Some(&Condition::RunIs(run_id.clone()))) {
                        Ok(true) => {}
                        Ok(false) => {
                            log(&format!("set {set}: another run took the lease, this one stops"));
                            notify(admin.as_deref(), &format!("Canarito listener: set {set} lost its lease, the run stopped"));
                            stop.store(true, Ordering::Relaxed);
                        }
                        Err(error) => log(&format!("set {set}: lease refresh failed: {error}")),
                    }
                    match write_cells(table.as_ref(), &cells_path, now(), Some(&cells)) {
                        Ok(read) => cells = read,
                        Err(error) => {
                            log(&format!("cells_failed: {error}"));
                            sink.notice("cells_failed", &format!("cells not read from the table: {error}"));
                        }
                    }
                }
                std::thread::sleep(Duration::from_secs(1));
            }
            (sink.lines, sink.writes, pending.len())
        })?
    };
    let stop_at = start + left.saturating_sub(STOP_BEFORE);
    let exit_at = start + left.saturating_sub(EXIT_BEFORE);
    crate::pool::run_shared(home.join("cells.txt"), TOPICS_PER_IDENTITY, crate::DEFRAG_HOUR_UTC, &home, evidence,
                            Some(stop_at), Some(exit_at), stop.clone(), witness);
    done.store(true, Ordering::Relaxed);
    let (lines, writes, unwritten) = sink.join().map_err(|_| "the sink thread panicked")?;
    if unwritten > 0 {
        notify(admin, &format!("Canarito listener: set {set} ended with {unwritten} rows not written to the table"));
    }
    log(&format!("set {set}: run ended, {lines} evidence lines, {writes} rows written, {unwritten} not written"));
    Ok(json!({"set": set, "evidence_lines": lines, "rows_written": writes, "rows_unwritten": unwritten,
              "lease_lost": stop.load(Ordering::Relaxed)}))
}

/// cells.txt from the CELL rows, written only when it changes (the pool follows the file). Rows past their
/// `expires` do not exist (design §2, rule for every reader).
fn write_cells(table: &dyn Table, path: &Path, now: f64, last: Option<&BTreeSet<String>>) -> Result<BTreeSet<String>> {
    let cells: BTreeSet<String> = live(table.query("CELL")?, now).filter_map(|row| row.get("sk")?.as_str().map(String::from)).collect();
    if last != Some(&cells) {
        let text: String = cells.iter().map(|cell| format!("{cell}\n")).collect();
        let temporary = path.with_extension("tmp");
        std::fs::write(&temporary, text)?;
        std::fs::rename(temporary, path)?;
    }
    Ok(cells)
}

/// Rows whose `expires` is not past. A row with no `expires` never expires.
pub fn live(rows: Vec<Item>, now: f64) -> impl Iterator<Item = Item> {
    rows.into_iter().filter(move |row| row.get("expires").and_then(Value::as_f64).is_none_or(|expires| expires >= now))
}

/// The witness's cells, or none when the row SETTING / witness-off exists: that row switches it off from the next run
/// on, with no new build (deploy/RUNBOOK.md section 11).
pub fn witness_cells(table: &dyn Table) -> Result<Vec<String>> {
    if table.query("SETTING")?.iter().any(|row| row.get("sk").is_some_and(|sk| sk == "witness-off")) {
        return Ok(Vec::new());
    }
    Ok(include_str!("witness_cells.txt").lines().filter(|line| !line.starts_with('#')).map(String::from).collect())
}

fn load_identities(table: &dyn Table, set: &str, home: &Path) -> Result<usize> {
    let mut count = 0;
    for row in table.query(&format!("ID#{set}"))? {
        let (Some(name), Some(text)) = (row.get("sk").and_then(Value::as_str), row.get("identity").and_then(Value::as_str)) else {
            continue;
        };
        if !valid_identity_name(name) {
            continue;
        }
        let identity: Value = serde_json::from_str(text).map_err(|_| format!("identity row {name} is not JSON"))?;
        save_private(&home.join(format!("{name}.identity.json")), &identity)?;
        count += 1;
    }
    Ok(count)
}

fn valid_identity_name(name: &str) -> bool {
    name == WITNESS || name.strip_prefix("id").is_some_and(|number| !number.is_empty() && number.chars().all(|digit| digit.is_ascii_digit()))
}

/// What one evidence line asks of the table and the admin link.
#[derive(Debug, Clone, PartialEq)]
pub enum Write {
    Put(Item),
    /// Only if the row is new: two runs of a handover hear the same push, the first put wins.
    PutNew(Item),
    Delete { pk: String, sk: String },
    /// The identity file was (re)written by a checkin: copy it to its ID row.
    Identity(String),
    Notice(String),
}

impl Write {
    /// The row it writes; a notice writes none.
    fn row(&self, set: &str) -> Option<(String, String)> {
        let of = |item: &Item, name: &str| item.get(name).and_then(Value::as_str).unwrap_or("").to_string();
        match self {
            Write::Put(item) | Write::PutNew(item) => Some((of(item, "pk"), of(item, "sk"))),
            Write::Delete { pk, sk } => Some((pk.clone(), sk.clone())),
            Write::Identity(name) => Some((format!("ID#{set}"), name.clone())),
            Write::Notice(_) => None,
        }
    }
}

#[derive(Debug, Clone)]
struct Login {
    cells: Vec<String>,
    up: bool,
    since: f64,
    heard: f64,
}

#[derive(Debug, Clone)]
struct LoginLog {
    at: f64,
    sk: String,
    topics: Vec<Value>,
    crisis: BTreeSet<String>,
}

/// Turns evidence lines into rows. No I/O, so every rule is tested without a table.
pub struct Sink {
    set: String,
    logins: BTreeMap<String, Login>,
    last_login: BTreeMap<String, LoginLog>,
    noticed: BTreeSet<String>,
    /// When the witness last wrote the PROVEN row.
    proven_at: f64,
    pub lines: u64,
    pub writes: u64,
}

impl Sink {
    pub fn new(set: &str) -> Sink {
        Sink { set: set.into(), logins: BTreeMap::new(), last_login: BTreeMap::new(), noticed: BTreeSet::new(),
               proven_at: 0.0, lines: 0, writes: 0 }
    }

    fn login_row(&self, name: &str, login: &Login, at: f64) -> Item {
        object(json!({"pk": "LOGIN", "sk": format!("{}#{name}", self.set), "cells": login.cells, "up": login.up,
                      "since": login.since, "heard": login.heard, "expires": at + LOGIN_TTL_S}))
    }

    fn loginlog_row(&self, log: &LoginLog) -> Item {
        object(json!({"pk": format!("LOGINLOG#{}", utc_date(log.at)), "sk": log.sk, "at": log.at, "topics": log.topics,
                      "crisis": log.crisis, "expires": log.at + REFERENCE_WINDOW_S}))
    }

    /// One notice per kind per run: the second refused login of a bad hour says nothing new.
    pub fn notice(&mut self, kind: &str, text: &str) -> Option<Write> {
        self.noticed.insert(kind.to_string()).then(|| Write::Notice(format!("Canarito listener, set {}: {text}", self.set)))
    }

    /// shared.py ListenerState.see for the LOGIN rows, CrisisReference.see for LOGINLOG, and the ALERT rows.
    pub fn see(&mut self, line: &Value) -> Vec<Write> {
        self.lines += 1;
        let kind = line.get("kind").and_then(Value::as_str).unwrap_or("");
        let at = line.get("at").and_then(Value::as_f64).unwrap_or(0.0);
        let name = line.get("identity").and_then(Value::as_str).unwrap_or("").to_string();
        if name == WITNESS {
            return self.see_witness(kind, line, at);
        }
        let mut writes = Vec::new();
        if NOTICE_KINDS.contains(&kind) {
            let error = line.get("error").and_then(Value::as_str).unwrap_or("");
            writes.extend(self.notice(kind, &format!("{name}: {kind}: {error}")));
        }
        match kind {
            "checkin" if valid_identity_name(&name) => writes.push(Write::Identity(name.clone())),
            "login" => {
                let topics: Vec<Value> = line.get("topics").and_then(Value::as_array).cloned().unwrap_or_default();
                let cells = topics.iter().filter_map(Value::as_str).filter_map(|topic| topic.strip_prefix("ea."))
                    .map(String::from).collect();
                let login = Login { cells, up: true, since: at, heard: at };
                writes.push(Write::Put(self.login_row(&name, &login, at)));
                self.logins.insert(name.clone(), login);
                let log = LoginLog { at, sk: format!("{at:.3}#{}#{name}", self.set), topics, crisis: BTreeSet::new() };
                writes.push(Write::Put(self.loginlog_row(&log)));
                self.last_login.insert(name.clone(), log);
            }
            "closed" => {
                if self.logins.remove(&name).is_some() {
                    writes.push(Write::Delete { pk: "LOGIN".into(), sk: format!("{}#{name}", self.set) });
                }
            }
            _ if DOWN_KINDS.contains(&kind) => {
                if let Some(login) = self.logins.get_mut(&name).filter(|login| login.up) {
                    login.up = false;
                    login.since = at;
                    let login = login.clone();
                    writes.push(Write::Put(self.login_row(&name, &login, at)));
                }
            }
            "alive" | "push" => {
                if let Some(login) = self.logins.get_mut(&name).filter(|login| login.up) {
                    login.heard = at;
                    let login = login.clone();
                    writes.push(Write::Put(self.login_row(&name, &login, at)));
                }
            }
            _ => {}
        }
        if kind == "push" {
            writes.extend(self.push(line, &name, at));
        }
        writes
    }

    /// The witness proves the channel and nothing else. No ALERT row: that is what starts the fan-out to the phones. No
    /// LOGIN row: its failure would make every phone say that alerts may not arrive. No LOGINLOG row: the canary
    /// would take its 50 cells for a phone's.
    /// Its refused logins and lost connections go to the log only; the admin link hears of a forgotten identity (at
    /// most one a day per set), and lambda_app.py tells when nothing proved the channel for days.
    fn see_witness(&mut self, kind: &str, line: &Value, at: f64) -> Vec<Write> {
        let live = |alert: &Value| alert["mode"] == "live";
        match kind {
            "checkin" => vec![Write::Identity(WITNESS.into())],
            "identity_forgotten" => {
                let notice = self.notice("witness refused", "Google refused the witness login; the next run asks for a new identity");
                std::iter::once(Write::Identity(WITNESS.into())).chain(notice).collect()
            }
            "undecodable" => {
                let error = line.get("error").and_then(Value::as_str).unwrap_or("");
                self.notice("witness undecodable", &format!("{WITNESS}: {kind}: {error}")).into_iter().collect()
            }
            "push" if at - self.proven_at >= PROVEN_EVERY_S
                && line.get("alerts").and_then(Value::as_array).is_some_and(|alerts| alerts.iter().any(live)) => {
                self.proven_at = at;
                vec![Write::Put(object(json!({"pk": "PROVEN", "sk": "-", "at": at as u64, "by": WITNESS})))]
            }
            _ => Vec::new(),
        }
    }

    fn push(&mut self, line: &Value, name: &str, at: f64) -> Vec<Write> {
        let alerts = line.get("alerts").and_then(Value::as_array).cloned().unwrap_or_default();
        let sha = line.get("sha").and_then(Value::as_str).unwrap_or("");
        let mut writes: Vec<Write> = alerts.iter().map(|alert| {
            let id = alert.get("id").and_then(Value::as_str).unwrap_or("-");
            Write::PutNew(object(json!({"pk": "ALERT", "sk": format!("{id}#{sha}"), "alert": alert.to_string(),
                                        "received": at, "expires": at + REFERENCE_WINDOW_S})))
        }).collect();
        let crisis: Vec<String> = alerts.iter()
            .filter(|alert| alert.get("kind").and_then(Value::as_str).is_some_and(|kind| CRISIS_KINDS.contains(&kind)))
            .filter_map(|alert| alert.get("id").and_then(Value::as_str).map(String::from)).collect();
        if let Some(log) = self.last_login.get_mut(name).filter(|log| at - log.at <= CANARY_WAIT_S) {
            let before = log.crisis.len();
            log.crisis.extend(crisis);
            if log.crisis.len() > before {
                let log = log.clone();
                writes.push(Write::Put(self.loginlog_row(&log)));
            }
        }
        writes
    }
}

fn object(value: Value) -> Item {
    value.as_object().cloned().unwrap_or_default()
}

/// "YYYY-MM-DD", UTC.
pub fn utc_date(at: f64) -> String {
    let (year, month, day) = civil((at / 86400.0).floor() as i64);
    format!("{year:04}-{month:02}-{day:02}")
}

/// Does the writes, ALERT rows first; the ones not done come back to be tried on the next round. A failed write is
/// never dropped: an ALERT row is the alert's hand-off to the fan-out. After a failed write the later writes to the
/// same row wait too: a Delete that went ahead of the Put before it would leave that Put to land later, a ghost row.
/// On the finishing round there is no next round and the Lambda is killed 15 s after it starts, so each write gets
/// one try and the first failure leaves every later write undone; what comes back is counted as not written.
/// An ALERT row never waits for another write: it is only ever put new, so its order against the others is free.
pub fn carry_out(table: &dyn Table, admin: Option<&str>, home: &Path, set: &str, sink: &mut Sink, mut writes: Vec<Write>,
                 finishing: bool) -> Vec<Write> {
    let is_alert = |write: &Write| matches!(write, Write::PutNew(item) if item.get("pk").is_some_and(|pk| pk == "ALERT"));
    writes.sort_by_key(|write| !is_alert(write));
    let put = |item: &Item, condition: Option<&Condition>| if finishing { table.put_once(item, condition) } else { table.put(item, condition) };
    let delete = |pk: &str, sk: &str| if finishing { table.delete_once(pk, sk, None) } else { table.delete(pk, sk, None) };
    let mut failed = Vec::new();
    let mut failed_rows = BTreeSet::new();
    for write in writes {
        let row = write.row(set);
        let waits = !is_alert(&write) && row.as_ref().is_some_and(|row| failed_rows.contains(row) || (finishing && !failed_rows.is_empty()));
        if waits {
            failed.push(write);
            continue;
        }
        let outcome = match &write {
            Write::Put(item) => put(item, None).map(|_| ()),
            Write::PutNew(item) => put(item, Some(&Condition::Absent)).map(|new| {
                if new && is_live_earthquake(item) {
                    metric("alert", json!({}));
                }
            }),
            Write::Delete { pk, sk } => delete(pk, sk).map(|_| ()),
            Write::Identity(name) => identity_row(home, set, name).and_then(|item| put(&item, None).map(|_| ())),
            Write::Notice(text) => {
                log(text);
                notify(admin, text);
                Ok(())
            }
        };
        match outcome {
            Ok(()) => sink.writes += u64::from(!matches!(write, Write::Notice(_))),
            Err(error) => {
                log(&format!("set {set}: table write failed, tried again next round: {error}"));
                if let Some(notice) = sink.notice("table", &format!("table writes failing: {error}")) {
                    let Write::Notice(text) = &notice else { unreachable!() };
                    log(text);
                    notify(admin, text);
                }
                failed_rows.extend(row);
                failed.push(write);
            }
        }
    }
    failed
}

/// The ALERT rows lambda_app.py's fan-out judges, so the two counts can be compared. `alert` is the row's JSON text.
pub fn is_live_earthquake(row: &Item) -> bool {
    let alert: Value = row.get("alert").and_then(Value::as_str).and_then(|text| serde_json::from_str(text).ok()).unwrap_or_default();
    alert["kind"] == "earthquake" && alert["mode"] == "live"
}

fn identity_row(home: &Path, set: &str, name: &str) -> Result<Item> {
    let path = home.join(format!("{name}.identity.json"));
    let text = std::fs::read_to_string(&path).map_err(|error| format!("{}: {error}", path.display()))?;
    let identity: Value = serde_json::from_str(&text).map_err(|_| format!("{} is not JSON", path.display()))?;
    Ok(object(json!({"pk": format!("ID#{set}"), "sk": name, "identity": identity.to_string()})))
}

/// The evidence file's new complete lines since the last call. A line still being written waits.
pub struct LineReader {
    path: PathBuf,
    offset: u64,
    partial: Vec<u8>,
}

impl LineReader {
    pub fn new(path: PathBuf) -> LineReader {
        LineReader { path, offset: 0, partial: Vec::new() }
    }

    pub fn lines(&mut self) -> Vec<Value> {
        let Ok(mut file) = std::fs::File::open(&self.path) else { return Vec::new() };
        let mut fresh = Vec::new();
        if file.seek(SeekFrom::Start(self.offset)).and_then(|_| file.read_to_end(&mut fresh)).is_err() {
            return Vec::new();
        }
        self.offset += fresh.len() as u64;
        self.partial.extend(fresh);
        let Some(end) = self.partial.iter().rposition(|byte| *byte == b'\n') else { return Vec::new() };
        let complete: Vec<u8> = self.partial.drain(..=end).collect();
        complete.split(|byte| *byte == b'\n').filter(|line| !line.is_empty())
            .filter_map(|line| serde_json::from_slice(line).ok()).collect()
    }
}
