//! The Lambda side: SigV4 against AWS's published test suite, the DynamoDB attribute form, the lease
//! conditions, the sink's rules, the Runtime API, and a whole run on a table in memory.

use crate::dynamo::{from_attributes, to_attributes, Condition, Dynamo, Item, Table};
use crate::lambda::{carry_out, invoke, is_live_earthquake, live, metric_line, next_invocation, utc_date, witness_cells, Invocation, LineReader, Sink, Write};
use crate::mcs::{now, Result};
use crate::sigv4::{amz_date, sign, Credentials};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{Read, Write as _};
use std::net::TcpListener;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

// ---------------------------------------------------------------- SigV4, AWS's test suite
// github.com/awslabs/aws-c-auth tests/aws-signing-test-suite/v4/<name>/header-signature.txt, 2015-08-30T12:36:00Z.

fn example(token: Option<&str>) -> Credentials {
    Credentials { access_key_id: "AKIDEXAMPLE".into(), secret_access_key: "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY".into(),
                  session_token: token.map(String::from) }
}

fn signature(method: &str, headers: &[(&str, &str)], body: &[u8], credentials: &Credentials) -> String {
    let signed = sign(method, headers, body, credentials, "us-east-1", "service", "20150830T123600Z");
    let authorization = &signed.last().unwrap().1;
    authorization.rsplit("Signature=").next().unwrap().to_string()
}

#[test]
fn sigv4_get_vanilla() {
    assert_eq!(signature("GET", &[("Host", "example.amazonaws.com")], b"", &example(None)),
               "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31");
}

#[test]
fn sigv4_post_vanilla() {
    assert_eq!(signature("POST", &[("Host", "example.amazonaws.com")], b"", &example(None)),
               "5da7c1a2acd57cee7505fc6676e4e544621c30862966e37dddb68e92efbe5d6b");
}

#[test]
fn sigv4_post_x_www_form_urlencoded() {
    let body = b"Param1=value1";
    let headers = [("Content-Type", "application/x-www-form-urlencoded"), ("Host", "example.amazonaws.com"),
                   ("Content-Length", "13"),
                   ("X-Amz-Content-Sha256", "9095672bbd1f56dfc5b65f3e153adc8731a4a654192329106275f4c7b24d0b6e")];
    assert_eq!(signature("POST", &headers, body, &example(None)),
               "d3875051da38690788ef43de4db0d8f280229d82040bfac253562e56c3f20e0b");
}

/// A Lambda role's credentials carry a session token, which is signed too.
#[test]
fn sigv4_post_sts_header_before() {
    let token = "AQoDYXdzEPT//////////wEXAMPLEtc764bNrC9SAPBSM22wDOk4x4HIZ8j4FZTwdQWLWsKWHGBuFqwAeMicRXmxfpSPfIeoIYRqTflfKD8YUuwthAx7mSEI/qkPpKPi/kMcGdQrmGdeehM4IC1NtBmUpp2wUE8phUZampKsburEDy0KPkyQDYwT7WZ0wq5VSXDvp75YU9HFvlRd8Tx6q6fE8YQcHNVXAkiY9q6d+xo0rKwT38xVqr7ZD0u0iPPkUL64lIZbqBAz+scqKmlzm8FDrypNC9Yjc8fPOLn9FX9KSYvKTr4rvx3iSIlTJabIQwj2ICCR/oLxBA==";
    assert_eq!(signature("POST", &[("Host", "example.amazonaws.com")], b"", &example(Some(token))),
               "85d96828115b5dc0cfc3bd16ad9e210dd772bbebba041836c64533a82be05ead");
}

#[test]
fn amz_date_and_utc_date() {
    assert_eq!(amz_date(1440938160), "20150830T123600Z");
    assert_eq!(utc_date(1796921193.357), "2026-12-10");
    assert_eq!(utc_date(1796947199.999), "2026-12-10");
    assert_eq!(utc_date(1796947200.0), "2026-12-11");
}

// ---------------------------------------------------------------- rows

fn item(value: Value) -> Item {
    value.as_object().cloned().unwrap()
}

#[test]
fn attributes_round_trip() {
    let row = item(json!({"pk": "LOGIN", "sk": "A#id1", "cells": ["8fd0d", "8fd0f"], "up": true, "heard": 1796921193.357,
                          "n": 3, "crisis": []}));
    let typed = to_attributes(&row);
    assert_eq!(typed["cells"], json!({"L": [{"S": "8fd0d"}, {"S": "8fd0f"}]}));
    assert_eq!(typed["heard"], json!({"N": "1796921193.357"}));
    assert_eq!(typed["up"], json!({"BOOL": true}));
    assert_eq!(from_attributes(&typed), row);
}

#[test]
fn lease_conditions() {
    let lease = |run: &str, heard: f64, expires: f64| item(json!({"pk": "LEASE", "sk": "A", "run_id": run, "heard": heard, "expires": expires}));
    let free = Condition::LeaseFree { now: 1000.0, stale_before: 820.0 };
    assert!(free.holds(None));
    assert!(!free.holds(Some(&lease("r1", 990.0, 2000.0))), "live and heard: taken");
    assert!(free.holds(Some(&lease("r1", 990.0, 999.0))), "past its expires");
    assert!(free.holds(Some(&lease("r1", 800.0, 2000.0))), "silent for over 180 s: its run died");
    let mine = Condition::RunIs("r1".into());
    assert!(mine.holds(Some(&lease("r1", 990.0, 2000.0))));
    assert!(!mine.holds(Some(&lease("r2", 990.0, 2000.0))));
    assert!(!mine.holds(None), "a released or deleted lease is not this run's");
    assert!(Condition::Absent.holds(None));
    assert!(!Condition::Absent.holds(Some(&lease("r1", 0.0, 0.0))));
}

/// Design §2: every reader treats a row past its `expires` as absent; a row with none never expires.
#[test]
fn expired_rows_do_not_exist() {
    let rows = vec![item(json!({"sk": "old", "expires": 99.0})), item(json!({"sk": "now", "expires": 100.0})),
                    item(json!({"sk": "forever"}))];
    let kept: Vec<String> = live(rows, 100.0).map(|row| row["sk"].as_str().unwrap().to_string()).collect();
    assert_eq!(kept, ["now", "forever"]);
}

// ---------------------------------------------------------------- the sink

fn puts(writes: &[Write]) -> Vec<&Item> {
    writes.iter().filter_map(|write| match write { Write::Put(item) => Some(item), _ => None }).collect()
}

fn login(sink: &mut Sink, name: &str, at: f64) -> Vec<Write> {
    sink.see(&json!({"at": at, "kind": "login", "identity": name, "topics": ["ea.8fd0d", "ea.8fd0f"]}))
}

#[test]
fn login_writes_its_login_row_and_its_log_row() {
    let mut sink = Sink::new("A");
    let writes = login(&mut sink, "id1", 1796921195.035);
    let rows = puts(&writes);
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["pk"], "LOGIN");
    assert_eq!(rows[0]["sk"], "A#id1");
    assert_eq!(rows[0]["cells"], json!(["8fd0d", "8fd0f"]));
    assert_eq!(rows[0]["up"], true);
    assert_eq!(rows[0]["expires"], json!(1796921195.035 + 3600.0));
    assert_eq!(rows[1]["pk"], "LOGINLOG#2026-12-10");
    assert_eq!(rows[1]["sk"], "1796921195.035#A#id1");
    assert_eq!(rows[1]["topics"], json!(["ea.8fd0d", "ea.8fd0f"]));
    assert_eq!(rows[1]["crisis"], json!([]));
    assert_eq!(rows[1]["expires"], json!(1796921195.035 + 172800.0));
}

/// shared.py ListenerState.see, rule by rule.
#[test]
fn login_rows_follow_listener_state() {
    let mut sink = Sink::new("B");
    login(&mut sink, "id1", 100.0);
    let alive = sink.see(&json!({"at": 220.0, "kind": "alive", "identity": "id1"}));
    assert_eq!(puts(&alive)[0]["heard"], json!(220.0));
    assert_eq!(puts(&alive)[0]["since"], json!(100.0));
    let down = sink.see(&json!({"at": 250.0, "kind": "disconnected", "identity": "id1", "error": "the push server sent Close"}));
    assert_eq!(puts(&down)[0]["up"], false);
    assert_eq!(puts(&down)[0]["since"], json!(250.0));
    assert!(sink.see(&json!({"at": 260.0, "kind": "alive", "identity": "id1"})).is_empty(), "a down login is not heard");
    assert!(sink.see(&json!({"at": 261.0, "kind": "disconnected", "identity": "id1"})).is_empty(), "already down");
    assert!(sink.see(&json!({"at": 262.0, "kind": "alive", "identity": "id9"})).is_empty(), "never logged in");
    assert_eq!(puts(&login(&mut sink, "id1", 270.0))[0]["up"], true);
    assert_eq!(sink.see(&json!({"at": 300.0, "kind": "closed", "identity": "id1"})),
               vec![Write::Delete { pk: "LOGIN".into(), sk: "B#id1".into() }]);
    assert!(sink.see(&json!({"at": 301.0, "kind": "closed", "identity": "id1"})).is_empty());
}

fn crisis_push(at: f64, name: &str, sha: &str) -> Value {
    json!({"at": at, "kind": "push", "identity": name, "sha": sha,
           "alerts": [{"id": "cmid:36aa61da782713de", "kind": "sos_alert", "mode": "live", "title": "Central Manabí Province floods"}]})
}

#[test]
fn a_push_is_an_alert_row_written_only_if_new() {
    let mut sink = Sink::new("A");
    login(&mut sink, "id3", 100.0);
    let writes = sink.see(&crisis_push(100.3, "id3", "4e9a4aca875adb27"));
    let alert = writes.iter().find_map(|write| match write { Write::PutNew(item) => Some(item), _ => None }).unwrap();
    assert_eq!(alert["pk"], "ALERT");
    assert_eq!(alert["sk"], "cmid:36aa61da782713de#4e9a4aca875adb27");
    assert_eq!(alert["received"], json!(100.3));
    let decoded: Value = serde_json::from_str(alert["alert"].as_str().unwrap()).unwrap();
    assert_eq!(decoded["title"], "Central Manabí Province floods");
}

/// deploy/daily.py compares these with the alerts lambda_app.py's stream() judged: the same two fields decide.
#[test]
fn only_a_live_earthquake_row_counts_as_an_alert_heard() {
    let row = |alert: Value| item(json!({"pk": "ALERT", "sk": "x#y", "alert": alert.to_string()}));
    assert!(is_live_earthquake(&row(json!({"kind": "earthquake", "mode": "live"}))));
    assert!(!is_live_earthquake(&row(json!({"kind": "earthquake", "mode": "test"}))));
    assert!(!is_live_earthquake(&row(json!({"kind": "sos_alert", "mode": "live"}))));
    assert!(!is_live_earthquake(&item(json!({"pk": "ALERT", "alert": "not json"}))));
}

/// The log filter takes whole JSON lines whose `canarito` is "metric".
#[test]
fn a_metric_line_is_json_with_its_kind() {
    let line = metric_line("run_end", json!({"set": "A", "code": "ended", "age_s": 1757.0, "planned_s": 1800})).to_string();
    assert_eq!(serde_json::from_str::<Value>(&line).unwrap(),
               json!({"canarito": "metric", "kind": "run_end", "set": "A", "code": "ended", "age_s": 1757.0, "planned_s": 1800}));
    assert!(!line.contains('\n'));
}

/// shared.py CrisisReference.see: a crisis push within 60 s of the login goes on that login's log row.
#[test]
fn a_crisis_at_login_goes_on_the_login_log() {
    let mut sink = Sink::new("A");
    login(&mut sink, "id3", 100.0);
    let writes = sink.see(&crisis_push(100.3, "id3", "aa"));
    let log = puts(&writes).into_iter().find(|row| row["pk"].as_str().unwrap().starts_with("LOGINLOG")).unwrap();
    assert_eq!(log["crisis"], json!(["cmid:36aa61da782713de"]));
    assert_eq!(log["sk"], "100.000#A#id3");
    let again = sink.see(&crisis_push(101.0, "id3", "aa"));
    assert!(puts(&again).iter().all(|row| row["pk"] == "LOGIN"), "the same crisis twice: no new log write");
    let late = sink.see(&crisis_push(161.0, "id3", "bb"));
    assert!(puts(&late).iter().all(|row| row["pk"] == "LOGIN"), "61 s after the login: not a crisis at login");
}

#[test]
fn checkins_copy_the_identity_and_failures_reach_the_admin_once() {
    let mut sink = Sink::new("A");
    assert_eq!(sink.see(&json!({"at": 1.0, "kind": "checkin", "identity": "id4", "spare": true})),
               vec![Write::Identity("id4".into())]);
    assert!(sink.see(&json!({"at": 1.0, "kind": "checkin", "identity": "../x"})).is_empty());
    let first = sink.see(&json!({"at": 2.0, "kind": "spare_failed", "identity": "id5", "error": "checkin answered 503"}));
    assert!(matches!(&first[..], [Write::Notice(text)] if text.contains("set A") && text.contains("id5: spare_failed: checkin answered 503")));
    assert!(sink.see(&json!({"at": 3.0, "kind": "spare_failed", "identity": "id6", "error": "again"})).is_empty());
}

#[test]
fn line_reader_waits_for_a_whole_line() {
    let path = std::env::temp_dir().join(format!("canarito-lines-{}", std::process::id()));
    std::fs::write(&path, "{\"kind\":\"cells\"}\n{\"kind\":\"lo").unwrap();
    let mut reader = LineReader::new(path.clone());
    assert_eq!(reader.lines(), vec![json!({"kind": "cells"})]);
    assert!(reader.lines().is_empty());
    std::fs::OpenOptions::new().append(true).open(&path).unwrap().write_all(b"gin\"}\n").unwrap();
    assert_eq!(reader.lines(), vec![json!({"kind": "login"})]);
    std::fs::remove_file(path).ok();
}

// ---------------------------------------------------------------- the Runtime API

#[test]
fn next_invocation_reads_id_deadline_and_event() {
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let api = server.local_addr().unwrap().to_string();
    let answer = std::thread::spawn(move || {
        let (mut socket, _) = server.accept().unwrap();
        let mut request = [0u8; 1024];
        let read = socket.read(&mut request).unwrap();
        let body = "{\"set\":\"B\"}";
        write!(socket, "HTTP/1.1 200 OK\r\nLambda-Runtime-Aws-Request-Id: 8eb8901e\r\nLambda-Runtime-Deadline-Ms: 1796923412190\r\n\
                        Content-Length: {}\r\n\r\n{body}", body.len()).unwrap();
        String::from_utf8_lossy(&request[..read]).into_owned()
    });
    let invocation = next_invocation(&api).unwrap();
    assert!(answer.join().unwrap().starts_with("GET /2018-06-01/runtime/invocation/next HTTP/1.0\r\n"));
    assert_eq!(invocation.request_id, "8eb8901e");
    assert_eq!(invocation.deadline_ms, 1796923412190);
    assert_eq!(invocation.event, json!({"set": "B"}));
}

/// A 410 or anything without an id is not an invocation: a run never starts on it (the probe's v1 bug).
#[test]
fn an_answer_without_an_id_is_not_an_invocation() {
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let api = server.local_addr().unwrap().to_string();
    std::thread::spawn(move || {
        let (mut socket, _) = server.accept().unwrap();
        socket.read(&mut [0u8; 1024]).unwrap();
        socket.write_all(b"HTTP/1.1 410 Gone\r\nContent-Length: 0\r\n\r\n").unwrap();
    });
    assert!(next_invocation(&api).is_err());
}

// ---------------------------------------------------------------- a run on a table in memory

#[derive(Default)]
struct FakeTable {
    rows: Mutex<BTreeMap<(String, String), Item>>,
    /// Reading this partition fails.
    broken_pk: Option<&'static str>,
    /// The next writes to this partition fail, this many of them.
    failing: Mutex<Option<(&'static str, u32)>>,
    /// Every write tried, as "put PK" or "delete PK".
    tried: Mutex<Vec<String>>,
}

fn key(item: &Item) -> (String, String) {
    (item["pk"].as_str().unwrap().into(), item["sk"].as_str().unwrap().into())
}

impl FakeTable {
    fn try_write(&self, what: &str, pk: &str) -> Result<()> {
        self.tried.lock().unwrap().push(format!("{what} {pk}"));
        if let Some((_, left)) = self.failing.lock().unwrap().as_mut().filter(|(failing, left)| *failing == pk && *left > 0) {
            *left -= 1;
            return Err("throttled".into());
        }
        Ok(())
    }
}

impl Table for FakeTable {
    fn put(&self, item: &Item, condition: Option<&Condition>) -> Result<bool> {
        self.try_write("put", &key(item).0)?;
        let mut rows = self.rows.lock().unwrap();
        if condition.is_some_and(|condition| !condition.holds(rows.get(&key(item)))) {
            return Ok(false);
        }
        rows.insert(key(item), item.clone());
        Ok(true)
    }

    fn delete(&self, pk: &str, sk: &str, condition: Option<&Condition>) -> Result<bool> {
        self.try_write("delete", pk)?;
        let mut rows = self.rows.lock().unwrap();
        let key = (pk.to_string(), sk.to_string());
        if condition.is_some_and(|condition| !condition.holds(rows.get(&key))) {
            return Ok(false);
        }
        rows.remove(&key);
        Ok(true)
    }

    fn query(&self, pk: &str) -> Result<Vec<Item>> {
        if self.broken_pk == Some(pk) {
            return Err("throttled".into());
        }
        Ok(self.rows.lock().unwrap().iter().filter(|((row_pk, _), _)| row_pk == pk).map(|(_, row)| row.clone()).collect())
    }
}

fn base(name: &str) -> std::path::PathBuf {
    std::env::temp_dir().join(format!("canarito-lambda-{name}-{}", std::process::id()))
}

#[test]
fn a_second_run_of_a_set_ends_at_once() {
    let fake = Arc::new(FakeTable::default());
    let start = now();
    fake.put(&item(json!({"pk": "LEASE", "sk": "A", "run_id": "first", "started": start, "heard": start, "expires": start + 1800.0})), None).unwrap();
    let table: Arc<dyn Table> = fake.clone();
    let invocation = Invocation { request_id: "second".into(), deadline_ms: ((start + 900.0) * 1000.0) as u64, event: json!({"set": "A"}) };
    let result = invoke(&table, &base("second"), &invocation).unwrap();
    assert_eq!(result, json!({"set": "A", "lease": "taken"}));
    assert_eq!(fake.query("LEASE").unwrap()[0]["run_id"], "first", "the first run keeps its lease");
}

/// No cells, so no login and no network: the two spare identities from the table cover the pool's refill.
/// Another run takes the lease 2 s in; this one stops at its next refresh, writes its lines and does not
/// release a lease that is no longer its own.
#[test]
fn a_run_loads_the_table_and_stops_when_its_lease_is_taken() {
    let fake = Arc::new(FakeTable::default());
    let identity = crate::mcs::Identity { android_id: 1, security_token: 2, ..Default::default() }.to_json().to_string();
    for name in ["id1", "id2"] {
        fake.put(&item(json!({"pk": "ID#B", "sk": name, "identity": identity})), None).unwrap();
    }
    fake.put(&item(json!({"pk": "CELL", "sk": "8fd0d", "expires": now() - 1.0})), None).unwrap();
    let table: Arc<dyn Table> = fake.clone();
    let deadline_ms = ((now() + 900.0) * 1000.0) as u64;
    let thief = {
        let fake = fake.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(2));
            let mut lease = fake.query("LEASE").unwrap().remove(0);
            lease.insert("run_id".into(), json!("thief"));
            fake.put(&lease, None).unwrap();
        })
    };
    let home = base("lease");
    let started = std::time::Instant::now();
    let result = invoke(&table, &home, &Invocation { request_id: "run1".into(), deadline_ms, event: json!({"set": "B"}) }).unwrap();
    thief.join().unwrap();
    assert!(started.elapsed() < Duration::from_secs(15), "stopped at the lease, not at the deadline");
    assert_eq!(result["lease_lost"], true);
    assert_eq!(fake.query("LEASE").unwrap()[0]["run_id"], "thief");
    let evidence = std::fs::read_to_string(home.join("B/evidence.jsonl")).unwrap();
    assert!(evidence.contains("\"count\":0"), "the expired cell was not loaded: {evidence}");
    assert!(evidence.contains("\"kind\":\"max_run\""));
    assert!(home.join("B/id1.identity.json").exists() && home.join("B/id2.identity.json").exists());
    std::fs::remove_dir_all(home).ok();
}

#[test]
fn the_admin_link_comes_in_the_event_and_only_as_https() {
    use crate::lambda::admin_link;
    assert_eq!(admin_link(&json!({"set": "A", "admin": "https://ntfy.sh/x"})).as_deref(), Some("https://ntfy.sh/x"));
    assert_eq!(admin_link(&json!({"set": "A", "admin": "http://ntfy.sh/x"})), None);
    assert_eq!(admin_link(&json!({"set": "A"})), None);
}

#[test]
fn too_little_time_takes_no_lease() {
    let fake = Arc::new(FakeTable::default());
    let table: Arc<dyn Table> = fake.clone();
    let invocation = Invocation { request_id: "short".into(), deadline_ms: ((now() + 60.0) * 1000.0) as u64, event: json!({"set": "A"}) };
    assert!(invoke(&table, &base("short"), &invocation).is_err());
    assert!(fake.query("LEASE").unwrap().is_empty());
}

/// The shortest run allowed (76 s to the deadline): it stops 45 s before it and releases its lease.
#[test]
fn a_run_ends_before_its_deadline_and_releases_its_lease() {
    let fake = Arc::new(FakeTable::default());
    let table: Arc<dyn Table> = fake.clone();
    let deadline = now() + 76.0;
    let invocation = Invocation { request_id: "whole".into(), deadline_ms: (deadline * 1000.0) as u64, event: json!({"set": "C"}) };
    let home = base("whole");
    let result = invoke(&table, &home, &invocation).unwrap();
    assert!(now() < deadline - 40.0, "ended {} s before the deadline", deadline - now());
    assert_eq!(result["lease_lost"], false);
    assert!(fake.query("LEASE").unwrap().is_empty(), "released");
    std::fs::remove_dir_all(home).ok();
}

// ---------------------------------------------------------------- the sink's writes

fn carry(table: &dyn Table, sink: &mut Sink, writes: Vec<Write>, finishing: bool) -> Vec<Write> {
    carry_out(table, None, &base("carry"), "A", sink, writes, finishing)
}

/// A LOGIN put failed, then the login closed: the delete must not go ahead of the put it follows, or the put lands on
/// the next round as a ghost row, up for an hour, of a login that is gone.
#[test]
fn a_failed_write_holds_the_later_writes_to_its_row() {
    let fake = FakeTable { failing: Mutex::new(Some(("LOGIN", 1))), ..Default::default() };
    let mut sink = Sink::new("A");
    let mut writes = login(&mut sink, "id1", 100.0);
    writes.extend(sink.see(&json!({"at": 160.0, "kind": "closed", "identity": "id1"})));
    let pending = carry(&fake, &mut sink, writes.clone(), false);
    assert_eq!(pending, vec![writes[0].clone(), writes[2].clone()], "the put and the delete behind it wait");
    assert_eq!(fake.query("LOGINLOG#1970-01-01").unwrap().len(), 1, "another row goes on");
    assert!(carry(&fake, &mut sink, pending, false).is_empty());
    assert!(fake.query("LOGIN").unwrap().is_empty(), "no ghost login");
}

/// An alert never waits for another row's tries: it goes first in every round, also ahead of rows already waiting.
#[test]
fn an_alert_row_goes_first_whatever_waits() {
    let fake = FakeTable { failing: Mutex::new(Some(("LOGIN", 1))), ..Default::default() };
    let mut sink = Sink::new("A");
    let logged_in = login(&mut sink, "id1", 100.0);
    let mut writes = carry(&fake, &mut sink, logged_in, false);
    writes.extend(sink.see(&quake_push(100.4, "id1", "live")));
    fake.failing.lock().unwrap().replace(("LOGIN", 1));
    fake.tried.lock().unwrap().clear();
    let pending = carry(&fake, &mut sink, writes, false);
    assert_eq!(fake.tried.lock().unwrap()[0], "put ALERT");
    assert_eq!(fake.query("ALERT").unwrap().len(), 1);
    assert_eq!(pending.len(), 2, "both LOGIN writes wait, in their order");
    assert_eq!(puts(&pending)[1]["heard"], json!(100.4));
}

/// Two identities hear one push. When the first ALERT put fails the second is still tried at once, as before: a
/// repeat of an alert's row has nothing to wait for, the first put wins.
#[test]
fn an_alert_row_never_waits_for_a_failed_one() {
    let fake = FakeTable { failing: Mutex::new(Some(("ALERT", 1))), ..Default::default() };
    let mut sink = Sink::new("A");
    let mut writes = Vec::new();
    for name in ["id1", "id2"] {
        login(&mut sink, name, 100.0);
        writes.extend(sink.see(&quake_push(100.4, name, "live")));
    }
    let pending = carry(&fake, &mut sink, writes, false);
    assert_eq!(fake.query("ALERT").unwrap().len(), 1, "the second identity's row went in");
    assert_eq!(pending.len(), 1, "only the failed one comes back");
}

/// A DynamoDB that answers every call with a 500, as in an outage, and the number of calls it got.
fn dynamo_down() -> (Dynamo, Arc<AtomicUsize>) {
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let endpoint = format!("http://{}", server.local_addr().unwrap());
    let calls = Arc::new(AtomicUsize::new(0));
    let counted = calls.clone();
    std::thread::spawn(move || {
        for mut socket in server.incoming().flatten() {
            counted.fetch_add(1, Ordering::SeqCst);
            socket.read(&mut [0u8; 65536]).ok();
            socket.write_all(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}").ok();
        }
    });
    (Dynamo::new("canarito-test".into(), "us-east-1".into(), Some(endpoint), example(None)), calls)
}

/// The Lambda is killed 15 s after the finishing round starts, and in an outage each try can wait 10 s: one try, the
/// alert's first, and its failure leaves every other row undone and counted. A notice still goes out.
#[test]
fn the_finishing_round_tries_once_and_stops_at_the_first_failure() {
    let (dynamo, calls) = dynamo_down();
    let mut sink = Sink::new("A");
    let mut writes = login(&mut sink, "id1", 100.0);
    writes.extend(sink.see(&quake_push(100.4, "id1", "live")));
    writes.extend(sink.notice("cells_failed", "cells not read from the table"));
    let started = Instant::now();
    let unwritten = carry(&dynamo, &mut sink, writes, true);
    assert_eq!(calls.load(Ordering::SeqCst), 1, "one try, of the ALERT row");
    assert!(matches!(&unwritten[0], Write::PutNew(item) if item["pk"] == "ALERT"));
    assert_eq!(unwritten.len(), 4, "every row, and not the notice");
    assert!(started.elapsed() < Duration::from_secs(3), "{:?}", started.elapsed());
}

// ---------------------------------------------------------------- the witness

fn quake_push(at: f64, name: &str, mode: &str) -> Value {
    json!({"at": at, "kind": "push", "identity": name, "sha": "aa",
           "alerts": [{"id": "8fae3-2026-12-08T19:51:42.677Z", "kind": "earthquake", "mode": mode, "magnitude": 4.45}]})
}

#[test]
fn the_witness_writes_a_proof_and_never_an_alert_a_login_or_a_login_log() {
    let mut sink = Sink::new("A");
    assert!(login(&mut sink, "witness", 10_000.0).is_empty());
    for kind in ["alive", "disconnected", "login_refused", "identity_failed", "closed"] {
        assert!(sink.see(&json!({"at": 10_001.0, "kind": kind, "identity": "witness", "error": "x"})).is_empty(), "{kind}");
    }
    assert!(sink.see(&quake_push(10_002.0, "witness", "test")).is_empty(), "a test alert proves nothing");
    assert!(sink.see(&json!({"at": 10_002.0, "kind": "push", "identity": "witness", "alerts": []})).is_empty());
    let proof = |at: u64| vec![Write::Put(item(json!({"pk": "PROVEN", "sk": "-", "at": at, "by": "witness"})))];
    assert_eq!(sink.see(&crisis_push(10_003.7, "witness", "aa")), proof(10_003));
    assert!(sink.see(&quake_push(10_004.0, "witness", "live")).is_empty(), "one proof an hour");
    assert_eq!(sink.see(&quake_push(13_604.0, "witness", "live")), proof(13_604));
    // The same quake on a phone's login is still its alert.
    login(&mut sink, "id1", 13_604.0);
    assert!(sink.see(&quake_push(13_605.0, "id1", "live")).iter().any(|write| matches!(write, Write::PutNew(row) if row["pk"] == "ALERT")));
}

#[test]
fn a_witness_failure_never_uses_up_the_notice_of_a_phones_login() {
    let mut sink = Sink::new("A");
    let forgotten = sink.see(&json!({"at": 1.0, "kind": "identity_forgotten", "identity": "witness"}));
    assert!(matches!(&forgotten[..], [Write::Identity(name), Write::Notice(_)] if name == "witness"));
    sink.see(&json!({"at": 1.0, "kind": "login_refused", "identity": "witness", "error": "x"}));
    assert!(matches!(&sink.see(&json!({"at": 1.0, "kind": "undecodable", "identity": "witness", "error": "x"}))[..], [Write::Notice(_)]));
    for kind in ["login_refused", "undecodable"] {
        let told = sink.see(&json!({"at": 2.0, "kind": kind, "identity": "id1", "error": "code 1"}));
        assert!(told.iter().any(|write| matches!(write, Write::Notice(_))), "{kind}");
    }
    assert_eq!(sink.see(&json!({"at": 3.0, "kind": "checkin", "identity": "witness"})), vec![Write::Identity("witness".into())]);
}

#[test]
fn the_witness_has_50_cells_unless_its_row_says_off() {
    let fake = FakeTable::default();
    let cells = witness_cells(&fake).unwrap();
    assert_eq!(cells.iter().collect::<std::collections::BTreeSet<_>>().len(), 50, "50 different cells");
    assert_eq!(cells.len(), 50, "all that one login takes");
    assert!(cells.iter().all(|cell| crate::s2::cell_center(cell).is_some()), "{cells:?}");
    fake.put(&item(json!({"pk": "SETTING", "sk": "witness-off"})), None).unwrap();
    assert!(witness_cells(&fake).unwrap().is_empty());
}

/// A whole run, ended by taking its lease after 3 s; the kinds of evidence each login left, in order.
fn kinds_by_login(test: &str, fake: FakeTable, rows: &[Value]) -> (BTreeMap<String, Vec<String>>, Arc<FakeTable>) {
    let fake = Arc::new(fake);
    let identity = crate::mcs::Identity { android_id: 1, security_token: 2, ..Default::default() }.to_json().to_string();
    for name in ["id1", "id2", "id3", "witness"] {
        fake.put(&item(json!({"pk": "ID#W", "sk": name, "identity": identity})), None).unwrap();
    }
    for row in rows {
        fake.put(&item(row.clone()), None).unwrap();
    }
    let thief = {
        let fake = fake.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(3));
            let mut lease = fake.query("LEASE").unwrap().remove(0);
            lease.insert("run_id".into(), json!("thief"));
            fake.put(&lease, None).unwrap();
        })
    };
    let (table, home): (Arc<dyn Table>, _) = (fake.clone(), base(test));
    let deadline_ms = ((now() + 900.0) * 1000.0) as u64;
    invoke(&table, &home, &Invocation { request_id: test.into(), deadline_ms, event: json!({"set": "W"}) }).unwrap();
    thief.join().unwrap();
    let mut kinds: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for line in std::fs::read_to_string(home.join("W/evidence.jsonl")).unwrap().lines() {
        let line: Value = serde_json::from_str(line).unwrap();
        if let Some(name) = line["identity"].as_str() {
            kinds.entry(name.into()).or_default().push(line["kind"].as_str().unwrap().into());
        }
    }
    std::fs::remove_dir_all(home).ok();
    (kinds, fake)
}

/// Nothing answers in a test build, so the witness's one try fails: it ends there and does not insist.
#[test]
fn a_run_with_no_phones_starts_the_witness_and_it_tries_once() {
    let (kinds, fake) = kinds_by_login("witness-alone", FakeTable::default(), &[]);
    assert_eq!(kinds["witness"], ["disconnected", "closed"]);
    for pk in ["LOGIN", "ALERT", "PROVEN"] {
        assert!(fake.query(pk).unwrap().is_empty(), "{pk}");
    }
    assert!(!fake.rows.lock().unwrap().keys().any(|(pk, _)| pk.starts_with("LOGINLOG")));
}

#[test]
fn the_witness_waits_for_the_phones_logins_and_its_row_keeps_it_off() {
    let phone = json!({"pk": "CELL", "sk": "8fd0d", "expires": now() + 86400.0});
    let (kinds, _) = kinds_by_login("witness-waits", FakeTable::default(), &[phone]);
    assert!(kinds["id1"].contains(&"disconnected".to_string()), "{kinds:?}");
    assert!(!kinds.contains_key("witness"), "the phone's login never answered: {kinds:?}");
    let (kinds, _) = kinds_by_login("witness-off", FakeTable::default(), &[json!({"pk": "SETTING", "sk": "witness-off"})]);
    assert!(!kinds.contains_key("witness"), "{kinds:?}");
}

/// Its switch may say off, so unknown means off. No phones here: with one, the witness would wait for it anyway.
#[test]
fn a_run_whose_witness_switch_cannot_be_read_goes_on_without_it() {
    let broken = || FakeTable { broken_pk: Some("SETTING"), ..Default::default() };
    assert!(witness_cells(&broken()).is_err());
    let (kinds, _) = kinds_by_login("witness-unread", broken(), &[]);
    assert!(!kinds.contains_key("witness"), "{kinds:?}");
}
