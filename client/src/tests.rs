//! One test per test in test_topic.py, same names, same fixture.

use crate::alert::{decode_alerts, inside, strongest_contour, Alert, Area, Contour};
use crate::mcs::{Connection, Identity, MCS_VERSION, TAG_DATA, TAG_LOGIN};
use crate::proto::{f_text, f_varint, parse, read_varint, varint};
use crate::s2::cell_token;
use base64::Engine;

// A real alert as it came over the wire (Panama, 31-Oct-2026), published by quake-alert-listener (MIT).
fn panama() -> Alert {
    let text = include_str!("../../testdata/quake_panama_20261031.b64");
    let compact: String = text.split_whitespace().collect();
    let raw = base64::engine::general_purpose::STANDARD.decode(compact).unwrap();
    let mut alerts = decode_alerts(&raw);
    assert_eq!(alerts.len(), 1);
    alerts.remove(0)
}

fn identity(android_id: u64, security_token: u64) -> Identity {
    Identity { android_id, security_token, ..Identity::default() }
}

// ---------------------------------------------------------------- Protobuf

#[test]
fn varint_round_trip() {
    for value in [0, 1, 127, 128, 300, 1 << 32, 1 << 63] {
        let encoded = varint(value);
        assert_eq!(read_varint(&encoded, 0), Some((value, encoded.len())));
    }
}

#[test]
fn truncated_varint_is_not_an_error() {
    assert_eq!(read_varint(b"\x80", 0), None);
}

#[test]
fn parse_keeps_repeated_fields_in_order() {
    let data = [f_text(29, "ea.8e443"), f_text(29, "ea.8fb27"), f_varint(2, 7)].concat();
    let fields = parse(&data);
    assert_eq!(fields.all_bytes(29).collect::<Vec<_>>(), [b"ea.8e443", b"ea.8fb27"]);
    assert_eq!(fields.number(2), Some(7.0));
}

#[test]
fn truncated_message_returns_what_was_read() {
    let whole = [f_varint(1, 5), f_text(2, "abcdef")].concat();
    assert_eq!(parse(&whole[..whole.len() - 3]).number(1), Some(5.0));
}

// ---------------------------------------------------------------- Cells

#[test]
fn tokens_match_the_published_ones() {
    assert_eq!(cell_token(6.2442, -75.5812, 8), "8e443"); // Medellín
    assert_eq!(cell_token(-33.4489, -70.6693, 8), "9662d"); // Santiago
}

// ---------------------------------------------------------------- Login

#[test]
fn login_carries_every_topic_in_field_29() {
    let connection = Connection::new(identity(42, 7), vec!["ea.8e443".into(), "ea.8fb27".into()]);
    let packet = connection.login_packet();
    assert_eq!(packet[..2], [MCS_VERSION, TAG_LOGIN]);
    let (length, start) = read_varint(&packet, 2).unwrap();
    let request = parse(&packet[start..start + length as usize]);
    assert_eq!(request.all_bytes(29).collect::<Vec<_>>(), [b"ea.8e443", b"ea.8fb27"]);
    assert_eq!(request.text(5).as_deref(), Some("7"));
}

#[test]
fn frame_split_across_reads_is_reassembled() {
    let mut connection = Connection::new(identity(1, 1), Vec::new());
    let frame = [vec![TAG_DATA], varint(300), vec![b'x'; 300]].concat();
    connection.buffer.extend_from_slice(&frame[..150]);
    assert_eq!(connection.pop_frame().unwrap(), None);
    connection.buffer.extend_from_slice(&frame[150..]);
    assert_eq!(connection.pop_frame().unwrap(), Some((TAG_DATA, vec![b'x'; 300])));
}

// ---------------------------------------------------------------- Alert

#[test]
fn real_alert_decodes() {
    let alert = panama();
    let quake = alert.quake.as_ref().unwrap();
    assert_eq!(alert.id.as_deref(), Some("8fad9-2026-10-31T15:50:25.645Z"));
    assert_eq!((alert.kind.as_str(), alert.mode.as_str()), ("earthquake", "live"));
    assert_eq!(quake.magnitude, Some(5.0));
    assert!((quake.lat.unwrap() - 7.4815).abs() < 5e-4);
    assert!((quake.lon.unwrap() - -80.2544).abs() < 5e-4);
    assert!((quake.origin.unwrap() - 1793461820.42).abs() < 5e-3);
    assert!(alert.issued.unwrap() > quake.origin.unwrap());
}

#[test]
fn three_contours_strongest_first() {
    let alert = panama();
    let levels: Vec<&str> = alert.quake.as_ref().unwrap().contours.iter().map(|contour| contour.mmi.as_str()).collect();
    assert_eq!(levels, ["5+", "4", "3"]);
}

#[test]
fn a_place_gets_the_strongest_contour_it_is_inside() {
    let alert = panama();
    let quake = alert.quake.as_ref().unwrap();
    assert_eq!(strongest_contour(&alert, quake.lat.unwrap(), quake.lon.unwrap()), Some("5+"));
    assert_eq!(strongest_contour(&alert, 7.41, -80.44), Some("4")); // Tonosí, 22 km
    assert_eq!(strongest_contour(&alert, 8.98, -79.52), None); // Panama City, 185 km
}

#[test]
fn circle_contour() {
    let circle = Contour { mmi: "3".into(), area: Area::Circle { center: (4.0, -74.0), radius_km: 50.0 } };
    assert!(inside(&circle, 4.3, -74.0));
    assert!(!inside(&circle, 5.0, -74.0));
}

#[test]
fn garbage_does_not_raise() {
    assert!(decode_alerts(b"\xff\xff\xff").is_empty());
}

// ---------------------------------------------------------------- Wiring: the push as it comes off the socket

use crate::listener::{Evidence, Listener, Place};
use serde_json::Value;
use std::collections::BTreeSet;
use std::path::PathBuf;
use std::sync::Arc;

// The first real alert topic.py got itself: Panama, 8-Dec-2026, live at M4.45, one MMI 3 contour.
const PANAMA_M445: &str = include_str!("../../testdata/quake_panama_20261208.b64");

fn scratch(name: &str) -> PathBuf {
    let folder = std::env::temp_dir().join(format!("canarito-topic-test-{}-{name}", std::process::id()));
    let _ = std::fs::remove_dir_all(&folder);
    std::fs::create_dir_all(&folder).unwrap();
    folder
}

fn keys(object: &Value) -> BTreeSet<&str> {
    object.as_object().unwrap().keys().map(String::as_str).collect()
}

#[test]
fn the_push_line_has_topic_py_keys() {
    let folder = scratch("push");
    let compact: String = PANAMA_M445.split_whitespace().collect();
    let raw = base64::engine::general_purpose::STANDARD.decode(compact).unwrap();
    let stanza = [f_text(5, "com.google.android.gms"), crate::proto::f_bytes(21, &raw)].concat();
    let place = |name: &str, lat: f64, lon: f64| Place { name: name.into(), lat, lon, cell: cell_token(lat, lon, 8) };
    let places = vec![place("Zapotillo", 7.7808, -81.5336), place("Montijo", 7.7, -81.1)];
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    Listener::new("test0", places, evidence, None, &folder).on_data(&stanza);

    let text = std::fs::read_to_string(folder.join("evidence.jsonl")).unwrap();
    let lines: Vec<Value> = text.lines().map(|line| serde_json::from_str(line).unwrap()).collect();
    assert_eq!(lines.len(), 1);
    let push = &lines[0];
    // topic.py's push line at 9c1b31d, key for key.
    assert_eq!(keys(push), BTreeSet::from(["at", "kind", "identity", "sender", "category", "app_data", "persistent_id",
                                           "sha", "repeated", "alerts", "raw"]));
    assert_eq!((push["kind"].as_str(), push["identity"].as_str()), (Some("push"), Some("test0")));
    let alert = &push["alerts"][0];
    // Every key of topic.py's alert except "decisions": the Decider stays in Python (design §7).
    assert_eq!(keys(alert), BTreeSet::from(["id", "kind", "mode", "issued", "magnitude", "lat", "lon", "depth_km",
                                            "origin", "wave_speed_mps", "contours", "places"]));
    assert_eq!((alert["kind"].as_str(), alert["mode"].as_str(), alert["magnitude"].as_f64()),
               (Some("earthquake"), Some("live"), Some(4.45)));
    assert!(alert["id"].as_str().unwrap().starts_with("8fae3"));
    for key in ["lat", "lon", "depth_km", "origin"] {
        assert!(alert[key].is_f64(), "{key} is {}", alert[key]);
    }
    let contours = alert["contours"].as_array().unwrap();
    assert_eq!(contours.len(), 1);
    assert_eq!(contours[0]["mmi"], "3");
    assert_eq!(alert["places"], serde_json::json!([{"name": "Zapotillo", "km": 19, "mmi": "3"},
                                                    {"name": "Montijo", "km": 30, "mmi": null}]));
    assert!(push["raw"].as_str().is_some_and(|raw| !raw.is_empty()));
    std::fs::remove_dir_all(folder).ok();
}

#[test]
fn a_second_listener_on_the_same_folder_is_refused() {
    let folder = scratch("lock");
    let held = crate::lock_home(&folder).unwrap();
    assert!(crate::lock_home(&folder).unwrap_err().contains("another listener"));
    drop(held);
    assert!(crate::lock_home(&folder).is_ok());
    std::fs::remove_dir_all(folder).ok();
}

// ---------------------------------------------------------------- Alive: one line per heartbeat while the server answers

use std::time::{Duration, Instant};

fn alive_lines(folder: &std::path::Path) -> Vec<Value> {
    std::fs::read_to_string(folder.join("evidence.jsonl")).unwrap_or_default().lines()
        .map(|line| serde_json::from_str(line).unwrap()).collect()
}

#[test]
fn an_alive_line_once_per_heartbeat_while_the_server_answers() {
    let folder = scratch("alive");
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    let listener = Listener::new("wide3", Vec::new(), evidence, None, &folder);
    let start = Instant::now();
    let at = |seconds: f64| start + Duration::from_secs_f64(seconds);
    let mut written = at(1000.0);
    for heard in [1030.0, 1119.9, 1120.0, 1200.0, 1240.0, 1500.0] {
        // 119.9 s: an answer a bit early still counts
        written = listener.note_alive(Some(at(heard)), written);
    }
    let lines = alive_lines(&folder);
    let seen: Vec<(&str, &str)> = lines.iter().map(|line| (line["kind"].as_str().unwrap(), line["identity"].as_str().unwrap())).collect();
    assert_eq!(seen, [("alive", "wide3"); 3]);
    assert_eq!(keys(&lines[0]), BTreeSet::from(["at", "kind", "identity"]));
    assert_eq!(written, at(1500.0));
    // Nothing new from the server: no more lines however long it waits.
    assert_eq!(listener.note_alive(Some(at(1500.0)), written), at(1500.0));
    assert_eq!(listener.note_alive(None, written), at(1500.0));
    assert_eq!(alive_lines(&folder).len(), 3);
    std::fs::remove_dir_all(folder).ok();
}

#[test]
fn answers_a_little_early_each_time_still_give_one_line_per_heartbeat() {
    let folder = scratch("alive-early");
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    let listener = Listener::new("wide3", Vec::new(), evidence, None, &folder);
    let start = Instant::now();
    let at = |seconds: f64| start + Duration::from_secs_f64(seconds);
    let mut written = at(1000.0);
    for heard in [1119.9, 1239.8, 1359.7] {
        // every answer 0.1 s inside the 120 s heartbeat
        written = listener.note_alive(Some(at(heard)), written);
    }
    assert_eq!(alive_lines(&folder).len(), 3);
    std::fs::remove_dir_all(folder).ok();
}

// ---------------------------------------------------------------- Shared server: cells.txt, spares, make-before-break

use crate::pool::{Action, CellsFile, Event, LostLine, Pool, BATCH_S, REFILL_EVERY_S, REPLACEMENT_WAIT_S};
use crate::s2::cell_center;

const NEVER: u64 = 99; // a defrag hour no clock reaches

fn starts(actions: &[Action]) -> Vec<(String, Vec<String>)> {
    actions.iter().filter_map(|action| match action {
        Action::Start { name, cells } => Some((name.clone(), cells.clone())),
        _ => None,
    }).collect()
}

fn closes(actions: &[Action]) -> Vec<String> {
    actions.iter().filter_map(|action| match action {
        Action::Close { name } => Some(name.clone()),
        _ => None,
    }).collect()
}

fn cells<T: AsRef<str>>(tokens: &[T]) -> BTreeSet<String> {
    tokens.iter().map(|token| token.as_ref().to_string()).collect()
}

fn medellin() -> String { cell_token(6.2442, -75.5812, 8) }
fn santiago() -> String { cell_token(-33.4489, -70.6693, 8) }
fn davao() -> String { cell_token(7.07, 125.61, 8) }
/// The next cell east of Medellín's, about 40 km away: what a moving phone adds.
fn next_to_medellin() -> String { cell_token(6.2442, -75.22, 8) }

#[test]
fn a_cell_center_falls_in_its_own_cell() {
    for lat in (-85..=85).step_by(17) {
        for lon in (-180..180).step_by(23) {
            let token = cell_token(f64::from(lat) + 0.3, f64::from(lon) + 0.7, 8);
            let (center_lat, center_lon) = cell_center(&token).unwrap();
            assert_eq!(cell_token(center_lat, center_lon, 8), token, "{lat},{lon}");
        }
    }
    assert_eq!(cell_center("zz"), None);
}

#[test]
fn cells_txt_is_read_again_only_when_it_changes() {
    let folder = scratch("cells");
    let path = folder.join("cells.txt");
    std::fs::write(&path, "8e443\n9662d\n\n").unwrap();
    let mut file = CellsFile::new(path.clone());
    assert_eq!(file.changed(), Some(Ok(cells(&["8e443", "9662d"]))));
    assert_eq!(file.changed(), None);
    // The server's way: a temp file, then a rename.
    std::fs::write(folder.join("cells.tmp"), "8e443\n8fae3\n").unwrap();
    std::fs::rename(folder.join("cells.tmp"), &path).unwrap();
    assert_eq!(file.changed(), Some(Ok(cells(&["8e443", "8fae3"]))));
    std::fs::remove_file(&path).unwrap();
    assert!(matches!(file.changed(), Some(Err(_))));
    assert_eq!(file.changed(), None); // a missing file is told once, not every second
    std::fs::remove_dir_all(folder).ok();
}

#[test]
fn the_first_cells_start_at_once_on_the_spares_then_on_new_identities() {
    let mut pool = Pool::new(2, NEVER, vec!["id1".into()], 1);
    let wanted = cells(&[&medellin(), &santiago(), &davao()]);
    let actions = pool.set_cells(wanted.clone(), 1000.0);
    let sorted: Vec<String> = wanted.into_iter().collect();
    assert_eq!(starts(&actions), [("id1".to_string(), sorted[..2].to_vec()), ("id2".to_string(), sorted[2..].to_vec())]);
    assert!(actions.contains(&Action::Checkin { name: "id3".into() })); // the pool is empty: refill
}

#[test]
fn a_cell_next_to_listened_ones_waits_for_the_batch_and_a_far_one_starts_at_once() {
    assert_ne!(next_to_medellin(), medellin());
    let mut pool = Pool::new(50, NEVER, Vec::new(), 0);
    pool.set_cells(cells(&[&medellin()]), 1000.0);
    // A phone driving east: its next cell joins the batch.
    assert!(starts(&pool.set_cells(cells(&[&medellin(), &next_to_medellin()]), 1010.0)).is_empty());
    assert!(starts(&pool.tick(1010.0 + BATCH_S - 1.0)).is_empty());
    assert_eq!(starts(&pool.tick(1010.0 + BATCH_S)).len(), 1);
    // A phone that landed in Santiago: nothing listens near it, so no waiting.
    let started = starts(&pool.set_cells(cells(&[&medellin(), &next_to_medellin(), &santiago()]), 1100.0));
    assert_eq!(started.iter().map(|(_, cells)| cells.clone()).collect::<Vec<_>>(), [vec![santiago()]]);
}

#[test]
fn a_new_cell_uses_a_spare_and_the_spares_refill_one_every_ten_minutes() {
    let mut pool = Pool::new(50, NEVER, Vec::new(), 0);
    assert_eq!(pool.tick(0.0), [Action::Checkin { name: "id1".into() }]);
    assert!(pool.tick(10.0).is_empty()); // one checkin at a time
    pool.on_event(Event::SpareReady("id1".into()));
    assert!(pool.tick(REFILL_EVERY_S - 1.0).is_empty());
    assert_eq!(pool.tick(REFILL_EVERY_S), [Action::Checkin { name: "id2".into() }]);
    pool.on_event(Event::SpareFailed("id2".into()));
    assert!(pool.tick(REFILL_EVERY_S + 100.0).is_empty()); // a failure waits its 10 minutes too
    let actions = pool.set_cells(cells(&[&santiago()]), 2.0 * REFILL_EVERY_S);
    assert_eq!(starts(&actions), [("id1".to_string(), vec![santiago()])]);
    assert_eq!(pool.spares.len(), 0);
}

/// Three small logins, packed into fewer by the defrag.
fn three_small_logins() -> (Pool, Vec<String>) {
    let mut pool = Pool::new(2, NEVER, Vec::new(), 0);
    let mut names = Vec::new();
    let mut wanted = BTreeSet::new();
    for (index, cell) in [medellin(), santiago(), davao()].into_iter().enumerate() {
        wanted.insert(cell);
        let started = starts(&pool.set_cells(wanted.clone(), 1000.0 + index as f64));
        names.push(started[0].0.clone());
    }
    for name in &names {
        pool.on_event(Event::LoggedIn(name.clone()));
    }
    (pool, names)
}

/// What run_shared would know from the pool's actions and the logins' answers: the cells on logins that answered.
#[derive(Default)]
struct Watcher {
    asked: std::collections::BTreeMap<String, BTreeSet<String>>,
    heard: std::collections::BTreeMap<String, BTreeSet<String>>,
}

impl Watcher {
    fn carry(&mut self, actions: &[Action]) {
        for action in actions {
            match action {
                Action::Start { name, cells } => {
                    self.asked.insert(name.clone(), cells.iter().cloned().collect());
                }
                Action::Close { name } => {
                    self.heard.remove(name);
                }
                _ => {}
            }
        }
    }

    /// Every login asked for answers, one after the other; `look` runs after each answer.
    fn answer_all(&mut self, pool: &mut Pool, look: &mut impl FnMut(&Watcher, &str)) {
        while let Some(name) = self.asked.keys().next().cloned() {
            let cells = self.asked.remove(&name).unwrap();
            self.heard.insert(name.clone(), cells);
            let actions = pool.on_event(Event::LoggedIn(name.clone()));
            self.carry(&actions);
            look(self, &format!("{name} answered"));
        }
    }

    fn hears(&self, area: &BTreeSet<String>) -> bool {
        let heard: BTreeSet<&String> = self.heard.values().flatten().collect();
        area.iter().all(|cell| heard.contains(cell))
    }
}

/// cn-agu.11.4: a person who follows moves from Bogotá to Medellín on an own server. cells.txt is what canarito.py
/// writes (shared.Cells: the new place's cells added, the old ones kept for 7 days). After every step, one of the two
/// areas is wholly on logins that answered, and the old one stays until the new one is.
#[test]
fn a_move_between_two_real_places_never_leaves_both_unheard() {
    // shared.cells_around(4.711, -74.072) and shared.cells_around(6.2442, -75.5812)
    let bogota = cells(&["8e3f1", "8e3f7", "8e3f9", "8e3fb", "8e3fd", "8e3ff", "8e401", "8e407", "8e409"]);
    let medellin = cells(&["8e441", "8e443", "8e445", "8e447", "8e45b", "8e45d", "8e465", "8e467", "8e469", "8e46b",
                           "8e46d", "8e46f"]);
    let mut pool = Pool::new(50, NEVER, vec!["id1".into(), "id2".into()], 2);
    let mut watcher = Watcher::default();
    watcher.carry(&pool.set_cells(bogota.clone(), 0.0));
    watcher.answer_all(&mut pool, &mut |_, _| {});
    assert!(watcher.hears(&bogota));
    let mut medellin_heard = false;
    let mut look = |watcher: &Watcher, step: &str| {
        assert!(watcher.hears(&bogota) || watcher.hears(&medellin), "both areas unheard after: {step}");
        assert!(medellin_heard || watcher.hears(&bogota), "Bogotá dropped before Medellín answered, after: {step}");
        medellin_heard |= watcher.hears(&medellin);
        assert!(!medellin_heard || watcher.hears(&medellin), "Medellín unheard again after: {step}");
    };
    let moved = pool.set_cells(&bogota | &medellin, 600.0);
    assert_eq!(starts(&moved).len(), 1, "a place nothing covers gets its login at once");
    watcher.carry(&moved);
    look(&watcher, "the move, before the new login answered");
    watcher.answer_all(&mut pool, &mut look);
    let week_later = 600.0 + 7.0 * 86400.0;
    let aged = pool.set_cells(medellin.clone(), week_later);
    assert!(closes(&aged).is_empty(), "a cell that left stays on its login until the defrag");
    watcher.carry(&aged);
    look(&watcher, "Bogotá's cells left cells.txt");
    let defrag = pool.defrag(week_later + 60.0);
    watcher.carry(&defrag);
    look(&watcher, "the defrag, before the replacements answered");
    watcher.answer_all(&mut pool, &mut look);
    assert!(watcher.hears(&medellin) && !watcher.hears(&bogota), "in the end Medellín only");
}

#[test]
fn the_defrag_closes_old_logins_only_after_every_replacement_answered() {
    let (mut pool, old) = three_small_logins();
    let actions = pool.defrag(2000.0);
    let new: Vec<String> = starts(&actions).into_iter().map(|(name, _)| name).collect();
    assert_eq!(new.len(), 2); // 3 cells, 2 a login
    assert!(closes(&actions).is_empty(), "make-before-break: nothing closes before the new logins answer");
    assert!(closes(&pool.on_event(Event::LoggedIn(new[0].clone()))).is_empty());
    let closed = closes(&pool.on_event(Event::LoggedIn(new[1].clone())));
    assert_eq!(closed, old);
    assert_eq!(pool.covered(), cells(&[&medellin(), &santiago(), &davao()]));
    // Once a closed login's thread wrote its last line, its identity is a spare again: no new checkin.
    pool.on_event(Event::Closed(old[0].clone()));
    assert!(pool.spares.contains(&old[0]));
}

#[test]
fn the_defrag_leaves_full_logins_alone_and_drops_cells_nobody_needs() {
    let (mut pool, _) = three_small_logins();
    let first = starts(&pool.defrag(2000.0));
    for (name, _) in &first {
        pool.on_event(Event::LoggedIn(name.clone()));
    }
    assert!(pool.defrag(2000.0).is_empty(), "already packed");
    // The server dropped Davao: the login that holds it is replaced without it.
    pool.set_cells(cells(&[&medellin(), &santiago()]), 5000.0);
    let second = starts(&pool.defrag(2000.0));
    assert!(second.is_empty() || second.iter().all(|(_, cells)| !cells.contains(&davao())));
    for (name, _) in &second {
        pool.on_event(Event::LoggedIn(name.clone()));
    }
    assert!(!pool.covered().contains(&davao()));
}

#[test]
fn the_defrag_runs_once_a_day_at_its_hour() {
    let at = |day: u64, hour: u64| (day * 86400 + hour * 3600) as f64;
    let mut pool = Pool::new(2, 9, Vec::new(), 0);
    let mut wanted = BTreeSet::new();
    for (index, cell) in [medellin(), santiago(), davao()].into_iter().enumerate() {
        wanted.insert(cell);
        let started = starts(&pool.set_cells(wanted.clone(), at(1, 3) + index as f64));
        pool.on_event(Event::LoggedIn(started[0].0.clone()));
    }
    assert!(starts(&pool.tick(at(1, 8))).is_empty());
    assert_eq!(starts(&pool.tick(at(1, 9))).len(), 2);
    assert!(starts(&pool.tick(at(1, 9) + 60.0)).is_empty(), "once a day");
}

#[test]
fn a_stopped_login_writes_closed_as_its_last_line() {
    let folder = scratch("closed");
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    let stop = Arc::new(std::sync::atomic::AtomicBool::new(true));
    let (events, inbox) = std::sync::mpsc::channel();
    Listener::for_cells("id7", &["8e443".to_string()], evidence, &folder, stop, events).run();
    let lines = alive_lines(&folder);
    assert_eq!(lines.len(), 1);
    assert_eq!(keys(&lines[0]), BTreeSet::from(["at", "kind", "identity", "topics"]));
    assert_eq!((lines[0]["kind"].as_str(), lines[0]["identity"].as_str()), (Some("closed"), Some("id7")));
    assert_eq!(lines[0]["topics"], serde_json::json!(["ea.8e443"]));
    assert_eq!(inbox.try_recv(), Ok(Event::Closed("id7".into())));
    std::fs::remove_dir_all(folder).ok();
}

#[test]
fn a_lost_line_gives_its_cells_to_another_login_at_once() {
    let mut pool = Pool::new(50, NEVER, vec!["id1".into()], 1);
    let first = starts(&pool.set_cells(cells(&[&medellin()]), 0.0));
    pool.on_event(Event::LoggedIn(first[0].0.clone()));
    pool.on_event(Event::Lost(first[0].0.clone()));
    let again = starts(&pool.tick(1.0));
    assert_eq!(again.len(), 1);
    assert_ne!(again[0].0, first[0].0, "a lost identity is not reused");
    assert_eq!(again[0].1, vec![medellin()]);
    assert!(!pool.spares.contains(&first[0].0));
}

#[test]
fn a_line_that_ends_unasked_writes_a_serious_line_and_closed() {
    let folder = scratch("lost");
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    let (events, inbox) = std::sync::mpsc::channel();
    let watch = |name: &str| LostLine { name: name.into(), cells: vec!["8e443".into()], evidence: evidence.clone(),
        stop: Arc::new(std::sync::atomic::AtomicBool::new(false)), events: events.clone() };
    drop(watch("id7")); // what a failed spawn does
    let panicking = watch("id8");
    assert!(std::thread::spawn(move || { let _watch = panicking; panic!("test") }).join().is_err());
    let lines = alive_lines(&folder);
    let kinds: Vec<(&str, &str)> = lines.iter()
        .map(|line| (line["kind"].as_str().unwrap(), line["identity"].as_str().unwrap())).collect();
    assert_eq!(kinds, [("identity_failed", "id7"), ("closed", "id7"), ("identity_failed", "id8"), ("closed", "id8")]);
    assert_eq!(keys(&lines[0]), BTreeSet::from(["at", "kind", "identity", "error"]));
    assert_eq!(lines[1]["topics"], serde_json::json!(["ea.8e443"]));
    assert_eq!(inbox.try_iter().collect::<Vec<_>>(), [Event::Lost("id7".into()), Event::Lost("id8".into())]);
    // A line asked to stop is not lost.
    let stopped = watch("id9");
    stopped.stop.store(true, std::sync::atomic::Ordering::Relaxed);
    drop(stopped);
    assert_eq!(alive_lines(&folder).len(), 4);
    std::fs::remove_dir_all(folder).ok();
}

#[test]
fn a_replacement_that_never_answers_is_dropped_and_the_old_logins_stay() {
    let (mut pool, old) = three_small_logins();
    let new: Vec<String> = starts(&pool.defrag(2000.0)).into_iter().map(|(name, _)| name).collect();
    pool.on_event(Event::LoggedIn(new[0].clone()));
    assert!(pool.tick(2000.0 + REPLACEMENT_WAIT_S - 1.0).is_empty());
    let actions = pool.tick(2000.0 + REPLACEMENT_WAIT_S);
    assert!(matches!(&actions[0], Action::Note { kind: "defrag_skipped", .. }), "{actions:?}");
    let mut closed = closes(&actions);
    closed.sort();
    assert_eq!(closed, new, "the replacements go, the old logins stay");
    assert!(starts(&actions).is_empty());
    assert_eq!(pool.covered(), cells(&[&medellin(), &santiago(), &davao()]));
    // Old logins are untouched: a late answer from the dropped one closes nothing.
    assert!(closes(&pool.on_event(Event::LoggedIn(new[1].clone()))).is_empty());
    assert_eq!(old.len(), 3);
}

#[test]
fn max_run_and_identity_set_are_checked() {
    let arguments = |text: &str| text.split(' ').map(String::from).collect::<Vec<_>>();
    let options = crate::listen_options(&arguments("--cells c.txt --max-run 1740 --identity-set B")).unwrap();
    assert_eq!(options.max_run, Some(Duration::from_secs(1740)));
    assert_eq!(options.identity_set.as_deref(), Some("B"));
    assert!(crate::listen_options(&arguments("--place a:1,2 --max-run 59")).is_err());
    assert!(crate::listen_options(&arguments("--place a:1,2 --identity-set ../A")).is_err());
}

#[test]
fn the_end_of_a_run_waits_only_for_logins_that_have_not_closed() {
    let (events, inbox) = std::sync::mpsc::channel();
    events.send(Event::LoggedIn("id2".into())).unwrap();
    events.send(Event::Closed("id1".into())).unwrap();
    events.send(Event::Lost("id3".into())).unwrap();
    let running: BTreeSet<String> = ["id1", "id2", "id3"].map(String::from).into();
    let started = Instant::now();
    let unclosed = crate::pool::wait_closed(&inbox, running, started + Duration::from_millis(200));
    assert_eq!(unclosed, vec!["id2".to_string()]);
    assert!(started.elapsed() >= Duration::from_millis(200), "it waits for id2 until the end");
}

// ---------------------------------------------------------------- the witness

fn login_named(name: &str, test: &str, last_checkin: f64) -> (Listener, std::path::PathBuf) {
    let folder = std::env::temp_dir().join(format!("canarito-{test}-{name}-{}", std::process::id()));
    std::fs::remove_dir_all(&folder).ok();
    let evidence = Arc::new(Evidence::new(folder.join("evidence.jsonl")).unwrap());
    let identity = Identity { last_checkin, checkin_interval_s: 172_800, ..identity(7, 8) };
    std::fs::write(folder.join(format!("{name}.identity.json")), identity.to_json().to_string()).unwrap();
    let (events, _inbox) = std::sync::mpsc::channel();
    (Listener::for_cells(name, &["8e443".into()], evidence, &folder, Arc::new(std::sync::atomic::AtomicBool::new(false)), events), folder)
}

fn kinds(folder: &std::path::Path) -> Vec<String> {
    std::fs::read_to_string(folder.join("evidence.jsonl")).unwrap_or_default().lines()
        .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap()["kind"].as_str().unwrap().to_string()).collect()
}

/// A test build has no way to Google, so the new identity a phone's login asks for fails; the witness asks for none.
#[test]
fn a_refused_witness_stops_and_asks_for_no_identity_while_a_phones_login_goes_on() {
    let refused = || -> crate::mcs::Failure { Box::new(crate::mcs::LoginRefused("login refused, code 1".into())) };
    let (mut phone, folder) = login_named("id1", "refused", crate::mcs::now());
    assert!(phone.goes_on_after(&refused()));
    assert_eq!(kinds(&folder), ["login_refused", "identity_failed"]);
    let (mut witness, folder) = login_named("witness", "refused", crate::mcs::now() - 3600.0);
    assert!(!witness.goes_on_after(&refused()));
    assert_eq!(kinds(&folder), ["login_refused"]);
    assert_eq!(Identity::load(&folder.join("witness.identity.json")).unwrap().android_id, 7, "kept: the next run tries it again");
}

#[test]
fn a_witness_refused_with_a_day_old_identity_forgets_it() {
    let (mut witness, folder) = login_named("witness", "forgets", crate::mcs::now() - 86_401.0);
    assert!(!witness.goes_on_after(&(Box::new(crate::mcs::LoginRefused("code 1".into())) as crate::mcs::Failure)));
    assert_eq!(kinds(&folder), ["login_refused", "identity_forgotten"]);
    assert!(Identity::load(&folder.join("witness.identity.json")).unwrap().is_empty());
}

#[test]
fn a_witness_tries_again_only_after_a_connection_that_held() {
    let (mut witness, _) = login_named("witness", "again", crate::mcs::now());
    assert!(!witness.goes_on_after(&"no MCS port answered".into()));
    let closed = || -> crate::mcs::Failure { "the push server sent Close".into() };
    witness.connected_at = Some(std::time::Instant::now());
    assert!(!witness.goes_on_after(&closed()), "accepted and closed at once: not to insist");
    witness.connected_at = std::time::Instant::now().checked_sub(std::time::Duration::from_secs(61));
    assert!(witness.goes_on_after(&closed()));
    let (mut phone, _) = login_named("id1", "again", crate::mcs::now());
    assert!(phone.goes_on_after(&"no MCS port answered".into()));
}

#[test]
fn the_pool_is_settled_with_no_phones_or_when_every_login_answered() {
    let mut pool = Pool::new(50, NEVER, Vec::new(), 0);
    assert!(!pool.settled(), "cells.txt not read yet: unknown is not no phones");
    pool.set_cells(BTreeSet::new(), 0.0);
    assert!(pool.settled());
    let started = starts(&pool.set_cells(cells(&[&medellin()]), 1.0));
    assert!(!pool.settled());
    pool.on_event(Event::LoggedIn(started[0].0.clone()));
    assert!(pool.settled());
    pool.set_cells(cells(&[&medellin(), &next_to_medellin()]), 2.0);
    assert!(!pool.settled(), "a cell waits for its batch");
}

/// Its name on a phone's login would make the sink drop that phone's alerts.
#[test]
fn a_closed_or_lost_witness_never_becomes_a_phones_login() {
    let mut pool = Pool::new(50, NEVER, Vec::new(), 0);
    for event in [Event::LoggedIn("witness".into()), Event::Closed("witness".into()), Event::Lost("witness".into())] {
        assert!(pool.on_event(event).is_empty());
    }
    assert!(pool.spares.is_empty());
    assert_eq!(starts(&pool.set_cells(cells(&[&medellin()]), 0.0))[0].0, "id1");
}
