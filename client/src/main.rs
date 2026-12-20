//! Receives Google's earthquake alerts with no Android: the Rust port of topic.py.
//!
//!     canarito-topic listen --place home:4.711,-74.072 --place parents:6.25,-75.56
//!     canarito-topic listen @places.args
//!     canarito-topic listen --cells /path/to/cells.txt      (the shared server's cells, followed live)
//!     canarito-topic decode FILE.b64
//!
//! Same protocol, identity files and evidence lines as topic.py, in its own folder (topic-rust),
//! so both can run side by side. topic.py stays the measuring instrument.
//! The protocol follows quake-alert-listener, MIT, Copyright (c) 2026 Juanipis & Contributors,
//! and Chromium's GCM client. Its licence: docs/licenses/quake-alert-listener.txt

mod alert;
mod dynamo;
mod lambda;
mod listener;
mod mcs;
mod pool;
mod proto;
mod s2;
mod sigv4;
#[cfg(test)]
mod tests;
#[cfg(test)]
mod lambda_tests;

use base64::Engine;
use listener::{log, save_private, Evidence, Listener, Place};
use serde_json::json;
use std::fs::{File, TryLockError};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// A real Play Services sends its own cell and 3 decoys. 4 is the only count known to be normal.
const TOPICS_PER_IDENTITY: usize = 4;
/// A test size: one login delivered on its 11th topic, the limit above that is not known.
const WIDE_TOPICS: usize = 50;
/// Shared mode: the size that runs today (owner, panel 9bb9d7), until a measurement says more is safe.
const SHARED_TOPICS_PER_IDENTITY: usize = 50;
/// ponytail: a fixed UTC hour, 4 am in Colombia where the first phones are; pick it from the push
/// counts per hour once phones spread over many time zones.
pub(crate) const DEFRAG_HOUR_UTC: u64 = 9;
/// `--max-run`: the logins are told to stop this long before the end. A login in the middle of a connect
/// needs up to 15 s for TCP and 15 s for TLS (mcs.rs CONNECT_TIMEOUT) before it sees the stop.
const STOP_BEFORE_END: Duration = Duration::from_secs(35);
/// And the process ends this long before it, closed lines or not: a Lambda at its timeout gets no clean exit.
const EXIT_BEFORE_END: Duration = Duration::from_secs(5);
const USAGE: &str = "usage: canarito-topic listen [@FILE] --place NAME:LAT,LON ... [--wide-place NAME:LAT,LON ...] [--notify-url URL]
       canarito-topic listen --cells FILE [--topics-per-identity N] [--defrag-hour UTC-HOUR]
       either form also takes [--max-run SECONDS] [--identity-set NAME]
       canarito-topic decode FILE.b64";

/// Its own folder, never topic.py's `topic/`: two clients on one identity make Google drop one socket.
fn home() -> PathBuf {
    std::env::var_os("CANARITO_HOME").map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".canarito")))
        .unwrap_or_else(|| PathBuf::from(".canarito"))
        .join("topic-rust")
}

/// Held for the life of the process: a second listener on the same folder would share its identities.
fn lock_home(home: &Path) -> Result<File, String> {
    std::fs::create_dir_all(home).map_err(|error| format!("{}: {error}", home.display()))?;
    let path = home.join("listen.lock");
    let lock = File::create(&path).map_err(|error| format!("{}: {error}", path.display()))?;
    match lock.try_lock() {
        Ok(()) => Ok(lock),
        Err(TryLockError::WouldBlock) => Err(format!("another listener already uses {}", home.display())),
        Err(TryLockError::Error(error)) => Err(format!("{}: {error}", path.display())),
    }
}

pub fn parse_place(value: &str) -> Result<Place, String> {
    let fail = || format!("not a place, expected NAME:LAT,LON: {value}");
    let (name, position) = value.split_once(':').ok_or_else(fail)?;
    let (lat, lon) = position.split_once(',').ok_or_else(fail)?;
    let (lat, lon): (f64, f64) = (lat.trim().parse().map_err(|_| fail())?, lon.trim().parse().map_err(|_| fail())?);
    Ok(Place { name: name.into(), lat, lon, cell: s2::cell_token(lat, lon, 8) })
}

/// "@file" reads one argument per line, as topic.py's argparse does: a long list of places lives in a file.
fn expand_arguments(arguments: impl Iterator<Item = String>) -> Result<Vec<String>, String> {
    let mut expanded = Vec::new();
    for argument in arguments {
        match argument.strip_prefix('@') {
            Some(path) => {
                let content = std::fs::read_to_string(path).map_err(|error| format!("{path}: {error}"))?;
                expanded.extend(content.lines().filter(|line| !line.is_empty()).map(String::from));
            }
            None => expanded.push(argument),
        }
    }
    Ok(expanded)
}

#[derive(Default)]
struct ListenOptions {
    places: Vec<Place>,
    wide: Vec<Place>,
    notify_url: Option<String>,
    cells: Option<PathBuf>,
    topics_per_identity: Option<usize>,
    defrag_hour: Option<u64>,
    max_run: Option<Duration>,
    identity_set: Option<String>,
}

fn listen_options(arguments: &[String]) -> Result<ListenOptions, String> {
    let mut options = ListenOptions::default();
    let mut rest = arguments.iter();
    while let Some(argument) = rest.next() {
        let (flag, inline) = match argument.split_once('=') {
            Some((flag, value)) if flag.starts_with("--") => (flag, Some(value.to_string())),
            _ => (argument.as_str(), None),
        };
        let mut value = || inline.clone().or_else(|| rest.next().cloned()).ok_or_else(|| format!("{flag} needs a value"));
        match flag {
            "--place" => options.places.push(parse_place(&value()?)?),
            "--wide-place" => options.wide.push(parse_place(&value()?)?),
            "--notify-url" => options.notify_url = Some(value()?),
            "--cells" => options.cells = Some(PathBuf::from(value()?)),
            "--topics-per-identity" => options.topics_per_identity = Some(number(flag, &value()?, 1..=1000)?),
            "--defrag-hour" => options.defrag_hour = Some(number(flag, &value()?, 0..=23)? as u64),
            "--max-run" => options.max_run = Some(Duration::from_secs(number(flag, &value()?, 60..=31_536_000)? as u64)),
            "--identity-set" => options.identity_set = Some(identity_set(&value()?)?),
            _ => return Err(format!("unknown argument {argument}\n{USAGE}")),
        }
    }
    let place_mode = !options.places.is_empty() || !options.wide.is_empty() || options.notify_url.is_some();
    let shared_only = options.topics_per_identity.is_some() || options.defrag_hour.is_some();
    match (&options.cells, place_mode) {
        (Some(_), true) => return Err(format!("--cells does not go with --place, --wide-place or --notify-url\n{USAGE}")),
        (None, _) if shared_only => return Err(format!("--topics-per-identity and --defrag-hour go with --cells\n{USAGE}")),
        (None, _) if options.places.is_empty() => return Err(format!("listen needs at least one --place, or --cells\n{USAGE}")),
        _ => {}
    }
    Ok(options)
}

fn number(flag: &str, value: &str, range: std::ops::RangeInclusive<usize>) -> Result<usize, String> {
    value.parse().ok().filter(|number| range.contains(number))
        .ok_or_else(|| format!("{flag} takes a number from {} to {}", range.start(), range.end()))
}

/// A folder name: runs that hand over to each other use two sets, so a new run never logs in on an
/// identity that the run it replaces still holds.
fn identity_set(value: &str) -> Result<String, String> {
    let valid = !value.is_empty() && value.len() <= 16 && value.chars().all(|character| character.is_ascii_alphanumeric());
    valid.then(|| value.to_string()).ok_or_else(|| format!("--identity-set takes 1 to 16 letters or digits: {value}"))
}

fn listen(options: ListenOptions) -> Result<(), String> {
    let started = Instant::now();
    let stop_at = options.max_run.map(|max_run| started + max_run.saturating_sub(STOP_BEFORE_END));
    let exit_at = options.max_run.map(|max_run| started + max_run.saturating_sub(EXIT_BEFORE_END));
    let home = options.identity_set.as_ref().map_or_else(home, |set| home().join(set));
    let _lock = lock_home(&home)?;
    let evidence = Arc::new(Evidence::new(home.join("evidence.jsonl")).map_err(|error| error.to_string())?);
    if let Some(cells) = options.cells {
        pool::run_shared(cells, options.topics_per_identity.unwrap_or(SHARED_TOPICS_PER_IDENTITY),
                         options.defrag_hour.unwrap_or(DEFRAG_HOUR_UTC), &home, evidence, stop_at, exit_at,
                         Arc::new(AtomicBool::new(false)), Vec::new());
        return Ok(());
    }
    let stop = Arc::new(AtomicBool::new(false));
    let mut listeners: Vec<Listener> = options.places.chunks(TOPICS_PER_IDENTITY).enumerate()
        .map(|(index, group)| Listener::new(&format!("listener{}", index + 1), group.to_vec(), evidence.clone(),
                                            options.notify_url.clone(), &home))
        .collect();
    // The test of "does Google cap topics per login": many cells on one socket, never notified.
    for (index, group) in options.wide.chunks(WIDE_TOPICS).enumerate() {
        let name = if index == 0 { "wide".to_string() } else { format!("wide{}", index + 1) };
        listeners.push(Listener::new(&name, group.to_vec(), evidence.clone(), None, &home));
    }
    // One entry per cell, the last place named for it wins, as topic.py's dict does.
    let mut by_cell: Vec<&Place> = Vec::new();
    for place in options.wide.iter().chain(&options.places) {
        match by_cell.iter_mut().find(|known| known.cell == place.cell) {
            Some(known) => *known = place,
            None => by_cell.push(place),
        }
    }
    let places_json = json!(by_cell.iter().map(|place| json!({"name": place.name, "lat": place.lat, "lon": place.lon,
                                                              "cell": place.cell})).collect::<Vec<_>>());
    save_private(&home.join("places.json"), &places_json).map_err(|error| error.to_string())?;
    let count = listeners.len();
    let mut threads = Vec::new();
    for listener in listeners {
        let listener = listener.stopped_by(stop.clone());
        let name = listener.name.clone();
        threads.push(std::thread::Builder::new().name(name).spawn(move || listener.run()).map_err(|error| error.to_string())?);
        std::thread::sleep(Duration::from_secs(2)); // not all identities at Google's door in the same second
    }
    log(&format!("{} cells on {count} connections, evidence in {}", by_cell.len(), evidence.path.display()));
    // A listener returns only when stopped. A panic aborts the whole process (Cargo.toml), so none dies alone.
    let Some((stop_at, exit_at)) = stop_at.zip(exit_at) else {
        for thread in threads {
            thread.join().map_err(|_| "a listener stopped".to_string())?;
        }
        return Ok(());
    };
    std::thread::sleep(stop_at.saturating_duration_since(Instant::now()));
    stop.store(true, Ordering::Relaxed);
    while Instant::now() < exit_at && threads.iter().any(|thread| !thread.is_finished()) {
        std::thread::sleep(Duration::from_millis(100));
    }
    let unclosed: Vec<&str> = threads.iter().filter(|thread| !thread.is_finished())
        .filter_map(|thread| thread.thread().name()).collect();
    log(&format!("max_run: stopped, {} logins did not close in time", unclosed.len()));
    evidence.write("max_run", json!({"unclosed": unclosed}));
    Ok(())
}

fn decode(path: &str) -> Result<(), String> {
    let text = std::fs::read_to_string(path).map_err(|error| format!("{path}: {error}"))?;
    let compact: String = text.split_whitespace().collect();
    let raw = base64::engine::general_purpose::STANDARD.decode(compact).map_err(|error| format!("{path}: {error}"))?;
    let alerts: Vec<_> = alert::decode_alerts(&raw).iter().map(alert::Alert::to_json).collect();
    println!("{}", serde_json::to_string_pretty(&alerts).unwrap_or_default());
    Ok(())
}

fn main() -> ExitCode {
    // As the Lambda's bootstrap: Lambda runs it with no arguments and the Runtime API in the environment.
    if std::env::args().len() == 1 && std::env::var_os("AWS_LAMBDA_RUNTIME_API").is_some() {
        return lambda::run();
    }
    let outcome = expand_arguments(std::env::args().skip(1)).and_then(|arguments| match arguments.split_first() {
        Some((command, rest)) if command == "listen" => listen(listen_options(rest)?),
        Some((command, [file])) if command == "decode" => decode(file),
        _ => Err(USAGE.into()),
    });
    match outcome {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
