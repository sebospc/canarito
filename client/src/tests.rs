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
