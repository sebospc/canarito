//! The anonymous checkin and the push connection (MCS) to mtalk.google.com, as topic.py does them.

use crate::proto::{f_bytes, f_fixed64, f_text, f_varint, parse, read_varint, varint, Fields};
use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use serde_json::{json, Value};
use std::error::Error;
use std::fmt;
use std::io::{self, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub type Failure = Box<dyn Error + Send + Sync>;
pub type Result<T> = std::result::Result<T, Failure>;

// A test never reaches Google: nothing answers at these addresses on this computer.
const CHECKIN_URL: &str = if cfg!(test) { "https://127.0.0.1/checkin" } else { "https://android.clients.google.com/checkin" };
const MCS_HOST: &str = if cfg!(test) { "127.0.0.1" } else { "mtalk.google.com" };
const MCS_PORTS: [u16; 2] = [5228, 443]; // 443 for networks that block 5228, as Chrome does
pub const MCS_VERSION: u8 = 41;
pub const TAG_PING: u8 = 0;
pub const TAG_ACK: u8 = 1;
pub const TAG_LOGIN: u8 = 2;
pub const TAG_LOGIN_RESPONSE: u8 = 3;
pub const TAG_CLOSE: u8 = 4;
pub const TAG_IQ: u8 = 7;
pub const TAG_DATA: u8 = 8;
pub const CONTROL_CATEGORY: &str = "com.google.android.gsf.gtalkservice";
pub const HEARTBEAT_S: u64 = 120;
const HEARTBEAT_ACK_TIMEOUT_S: u64 = 60;
const CHECKIN_INTERVAL_S: u64 = 2 * 24 * 3600;
const CHECKIN_MIN_INTERVAL_S: u64 = 12 * 3600;
const MAX_FRAME_BYTES: u64 = 4 * 1024 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
}

#[derive(Debug)]
pub struct LoginRefused(pub String);

impl fmt::Display for LoginRefused {
    fn fmt(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

impl Error for LoginRefused {}

fn failure(message: impl Into<String>) -> Failure {
    message.into().into()
}

// ---------------------------------------------------------------- TLS and a small HTTPS POST

fn tls_config() -> Arc<ClientConfig> {
    static CONFIG: OnceLock<Arc<ClientConfig>> = OnceLock::new();
    CONFIG.get_or_init(|| {
        let roots = RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
        // ring lacks post-quantum key exchange, hence rustls' deprecation; aws-lc-rs needs cmake and a long C build.
        #[allow(deprecated)]
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let config = ClientConfig::builder_with_provider(provider).with_safe_default_protocol_versions()
            .expect("ring supports the default TLS versions")
            .with_root_certificates(roots).with_no_client_auth();
        Arc::new(config)
    }).clone()
}

type Tls = StreamOwned<ClientConnection, TcpStream>;

fn open_tls(host: &str, port: u16) -> Result<Tls> {
    let socket = open_plain(host, port)?;
    socket.set_read_timeout(Some(CONNECT_TIMEOUT))?;
    let name = ServerName::try_from(host.to_string())?;
    Ok(StreamOwned::new(ClientConnection::new(tls_config(), name)?, socket))
}

/// POST over HTTPS and return the body of a 2xx answer.
pub fn https_post(url: &str, headers: &[(&str, &str)], body: &[u8]) -> Result<Vec<u8>> {
    if !url.starts_with("https://") {
        return Err(failure(format!("not an https link: {url}")));
    }
    let answer = http("POST", url, headers, body, Some(CONNECT_TIMEOUT))?;
    if !(200..300).contains(&answer.status) {
        return Err(failure(format!("{} answered {}", answer.host, answer.status_line)));
    }
    Ok(answer.body)
}

pub struct Answer {
    pub status: u16,
    pub status_line: String,
    pub head: String,
    pub body: Vec<u8>,
    host: String,
}

impl Answer {
    pub fn header(&self, wanted: &str) -> Option<&str> {
        self.head.lines().find_map(|line| {
            let (name, value) = line.split_once(':')?;
            name.trim().eq_ignore_ascii_case(wanted).then(|| value.trim())
        })
    }
}

/// One request over http:// (the Lambda Runtime API, a local DynamoDB) or https://. HTTP/1.0, so the answer
/// is never chunked and ends when the server closes. `timeout` None waits for ever: the Runtime API's
/// "next invocation" answers only when there is one.
pub fn http(method: &str, url: &str, headers: &[(&str, &str)], body: &[u8], timeout: Option<Duration>) -> Result<Answer> {
    let (tls, rest) = match (url.strip_prefix("https://"), url.strip_prefix("http://")) {
        (Some(rest), _) => (true, rest),
        (None, Some(rest)) => (false, rest),
        _ => return Err(failure(format!("not an http link: {url}"))),
    };
    let (authority, path) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
    let (host, port) = match authority.rsplit_once(':') {
        Some((host, port)) => (host, port.parse()?),
        None => (authority, if tls { 443 } else { 80 }),
    };
    let mut request = format!("{method} {} HTTP/1.0\r\nHost: {authority}\r\nContent-Length: {}\r\n",
                              if path.is_empty() { "/" } else { path }, body.len());
    for (name, value) in headers {
        request.push_str(&format!("{name}: {value}\r\n"));
    }
    request.push_str("\r\n");
    let mut answer = Vec::new();
    let read = if tls {
        let mut stream = open_tls(host, port)?;
        stream.sock.set_read_timeout(timeout)?;
        send_and_read(&mut stream, &request, body, &mut answer)
    } else {
        let mut stream = open_plain(host, port)?;
        stream.set_read_timeout(timeout)?;
        send_and_read(&mut stream, &request, body, &mut answer)
    };
    match read {
        Ok(()) => {}
        // Many servers close without a TLS close_notify; the length check below catches a cut answer.
        Err(error) if error.kind() == io::ErrorKind::UnexpectedEof => {}
        Err(error) => return Err(error.into()),
    }
    let split = answer.windows(4).position(|window| window == b"\r\n\r\n")
        .ok_or_else(|| failure(format!("{host} answered without HTTP headers")))?;
    let head = String::from_utf8_lossy(&answer[..split]).into_owned();
    let content = answer.split_off(split + 4);
    let status_line = head.lines().next().unwrap_or("").to_string();
    let status = status_line.split_whitespace().nth(1).and_then(|code| code.parse().ok())
        .ok_or_else(|| failure(format!("{host} answered {status_line}")))?;
    let answer = Answer { status, status_line, head, body: content, host: host.to_string() };
    let declared = answer.header("content-length").and_then(|value| value.parse::<usize>().ok());
    if declared.is_some_and(|length| answer.body.len() < length) {
        return Err(failure(format!("{host} answer cut at {} of {} bytes", answer.body.len(), declared.unwrap())));
    }
    Ok(answer)
}

fn send_and_read(stream: &mut impl ReadWrite, request: &str, body: &[u8], answer: &mut Vec<u8>) -> io::Result<()> {
    stream.write_all(request.as_bytes())?;
    stream.write_all(body)?;
    stream.flush()?;
    stream.read_to_end(answer).map(|_| ())
}

trait ReadWrite: Read + Write {}
impl<T: Read + Write> ReadWrite for T {}

fn open_plain(host: &str, port: u16) -> Result<TcpStream> {
    let mut last_error: Failure = failure(format!("{host} has no address"));
    for address in (host, port).to_socket_addrs()? {
        match TcpStream::connect_timeout(&address, CONNECT_TIMEOUT) {
            Ok(socket) => {
                socket.set_write_timeout(Some(CONNECT_TIMEOUT))?;
                return Ok(socket);
            }
            Err(error) => last_error = error.into(),
        }
    }
    Err(last_error)
}

// ---------------------------------------------------------------- identity (checkin)

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Identity {
    pub android_id: u64,
    pub security_token: u64,
    pub digest: Option<String>,
    pub last_checkin: f64,
    pub checkin_interval_s: u64,
    pub created_at: f64,
}

impl Identity {
    pub fn is_empty(&self) -> bool {
        self.android_id == 0
    }

    pub fn checkin_due(&self) -> bool {
        now() - self.last_checkin >= self.checkin_interval_s as f64
    }

    pub fn load(path: &Path) -> Result<Identity> {
        if !path.exists() {
            return Ok(Identity::default());
        }
        let saved: Value = serde_json::from_slice(&std::fs::read(path)?)?;
        Ok(Identity {
            android_id: saved["android_id"].as_u64().unwrap_or(0),
            security_token: saved["security_token"].as_u64().unwrap_or(0),
            digest: saved["digest"].as_str().map(String::from),
            last_checkin: saved["last_checkin"].as_f64().unwrap_or(0.0),
            checkin_interval_s: saved["checkin_interval_s"].as_u64().unwrap_or(0),
            created_at: saved["created_at"].as_f64().unwrap_or(0.0),
        })
    }

    pub fn to_json(&self) -> Value {
        json!({"android_id": self.android_id, "security_token": self.security_token, "digest": self.digest,
               "last_checkin": self.last_checkin, "checkin_interval_s": self.checkin_interval_s,
               "created_at": self.created_at})
    }
}

/// The request a Pixel 6 with Play Services sends. Both projects that got real alerts use it.
fn checkin_request(identity: &Identity) -> Vec<u8> {
    let build = [
        f_text(1, "google/oriole/oriole:14/UP1A.231005.007/10754064:user/release-keys"),
        f_text(2, "oriole"), f_text(3, "Google"), f_text(4, "g5123b-230810-230919-B-10762410"),
        f_text(5, "slider-1.2-10492471"), f_text(6, "android-google"), f_varint(7, now() as u64),
        f_varint(8, 240913000), f_text(9, "oriole"), f_varint(10, 34), f_text(11, "Pixel 6"),
        f_text(12, "Google"), f_text(13, "oriole"), f_varint(14, 0),
    ].concat();
    // 12: DEVICE_ANDROID_OS
    let checkin = [f_bytes(1, &build), f_varint(2, 0), f_varint(9, 0), f_varint(12, 1)].concat();
    let mut body = f_varint(2, identity.android_id);
    if let Some(digest) = identity.digest.as_deref().filter(|digest| !digest.is_empty()) {
        body.extend(f_text(3, digest));
    }
    [body, f_bytes(4, &checkin), f_text(6, "en_US"), f_text(12, "UTC"),
     f_fixed64(13, identity.security_token), f_varint(14, 3), f_varint(22, 0)].concat()
}

/// A new identity when `identity` is empty, else a refresh of the same one.
pub fn checkin(identity: &Identity) -> Result<Identity> {
    let raw = https_post(CHECKIN_URL, &[("Content-Type", "application/x-protobuf")], &checkin_request(identity))?;
    let answer = parse(&raw);
    let (android_id, token) = (answer.fixed64(7).unwrap_or(0), answer.fixed64(8).unwrap_or(0));
    if android_id == 0 || token == 0 {
        return Err(failure("checkin answered without an identity"));
    }
    let interval = answer.all_bytes(5).map(parse)
        .find(|setting| setting.text(1).as_deref() == Some("checkin_interval"))
        .and_then(|setting| setting.text(2)?.parse::<u64>().ok())
        .unwrap_or(CHECKIN_INTERVAL_S);
    Ok(Identity {
        android_id,
        security_token: token,
        digest: answer.text(4).filter(|digest| !digest.is_empty()).or_else(|| identity.digest.clone()),
        last_checkin: now(),
        checkin_interval_s: interval.clamp(CHECKIN_MIN_INTERVAL_S, 7 * 24 * 3600),
        created_at: if identity.created_at != 0.0 { identity.created_at } else { now() },
    })
}

// ---------------------------------------------------------------- the connection

/// One identity, one socket, a few cells.
pub struct Connection {
    identity: Identity,
    topics: Vec<String>,
    stream: Option<Tls>,
    pub buffer: Vec<u8>,
    /// Stream id: every packet we got this session, the login response is 1.
    received: u64,
    last_ping: Instant,
    awaiting_ack_since: Option<Instant>,
    /// When the last packet from the server came.
    pub last_heard: Option<Instant>,
}

impl Connection {
    pub fn new(identity: Identity, topics: Vec<String>) -> Connection {
        Connection { identity, topics, stream: None, buffer: Vec::new(), received: 0,
                     last_ping: Instant::now(), awaiting_ack_since: None, last_heard: None }
    }

    pub fn login_packet(&self) -> Vec<u8> {
        let android_id = self.identity.android_id;
        let setting = |name: &str, value: &str| f_bytes(8, &[f_text(1, name), f_text(2, value)].concat());
        let mut request = [
            f_text(1, "android-34"), f_text(2, "mcs.android.com"), f_text(3, &android_id.to_string()),
            f_text(4, &android_id.to_string()), f_text(5, &self.identity.security_token.to_string()),
            f_text(6, &format!("android-{android_id:x}")), setting("new_vc", "1"),
            setting("hbping", &(HEARTBEAT_S * 1000).to_string()),
            f_varint(12, 0), f_varint(14, 1), f_varint(16, 2), f_varint(17, 1),
        ].concat();
        // 29 is the field no public proto names: the topics this socket listens to.
        for topic in &self.topics {
            request.extend(f_text(29, topic));
        }
        [vec![MCS_VERSION, TAG_LOGIN], varint(request.len() as u64), request].concat()
    }

    pub fn connect(&mut self) -> Result<()> {
        self.close();
        let mut last_error = None;
        for port in MCS_PORTS {
            match open_tls(MCS_HOST, port) {
                Ok(stream) => {
                    stream.get_ref().set_nodelay(true).ok();
                    self.stream = Some(stream);
                    break;
                }
                Err(error) => last_error = Some(error),
            }
        }
        if self.stream.is_none() {
            return Err(last_error.unwrap_or_else(|| failure("no MCS port answered")));
        }
        self.buffer.clear();
        let login = self.login_packet();
        self.write(&login)?;
        while self.buffer.is_empty() {
            self.fill(true)?;
        }
        if self.buffer[0] != MCS_VERSION {
            return Err(failure(format!("unexpected MCS version {}", self.buffer[0])));
        }
        self.buffer.remove(0);
        let (tag, payload) = loop {
            if let Some(frame) = self.pop_frame()? {
                break frame;
            }
            self.fill(true)?;
        };
        if tag != TAG_LOGIN_RESPONSE {
            return Err(failure(format!("expected a login response, got tag {tag}")));
        }
        let error = parse(&payload).message(3);
        if let Some(code) = error.number(1).filter(|code| *code != 0.0) {
            return Err(Box::new(LoginRefused(format!("login refused, code {code}: {}", error.text(2).unwrap_or_default()))));
        }
        self.received = 1;
        self.last_ping = Instant::now();
        self.awaiting_ack_since = None;
        self.stream.as_ref().unwrap().get_ref().set_read_timeout(Some(Duration::from_secs(1)))?;
        Ok(())
    }

    pub fn close(&mut self) {
        if let Some(mut stream) = self.stream.take() {
            stream.conn.send_close_notify();
            stream.flush().ok();
        }
    }

    fn write(&mut self, data: &[u8]) -> Result<()> {
        let stream = self.stream.as_mut().ok_or_else(|| failure("not connected"))?;
        stream.write_all(data)?;
        stream.flush()?;
        Ok(())
    }

    /// Reads what the socket has. Ok(false) after a quiet second, unless an answer is required.
    fn fill(&mut self, required: bool) -> Result<bool> {
        let stream = self.stream.as_mut().ok_or_else(|| failure("not connected"))?;
        let mut chunk = [0u8; 16384];
        match stream.read(&mut chunk) {
            Ok(0) => Err(failure("the push server closed the connection")),
            Ok(size) => {
                self.buffer.extend_from_slice(&chunk[..size]);
                Ok(true)
            }
            Err(error) if matches!(error.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {
                if required { Err(failure("no answer from the push server")) } else { Ok(false) }
            }
            Err(error) => Err(error.into()),
        }
    }

    /// One whole (tag, payload) from the buffer, or None. A frame may span TLS records.
    pub fn pop_frame(&mut self) -> Result<Option<(u8, Vec<u8>)>> {
        if self.buffer.is_empty() {
            return Ok(None);
        }
        let Some((length, start)) = read_varint(&self.buffer, 1) else { return Ok(None) };
        if length > MAX_FRAME_BYTES {
            return Err(failure(format!("frame of {length} bytes: the stream is corrupt")));
        }
        let end = start + length as usize;
        if self.buffer.len() < end {
            return Ok(None);
        }
        let frame = (self.buffer[0], self.buffer[start..end].to_vec());
        self.buffer.drain(..end);
        Ok(Some(frame))
    }

    fn send(&mut self, tag: u8, payload: &[u8]) -> Result<()> {
        self.write(&[vec![tag], varint(payload.len() as u64), payload.to_vec()].concat())
    }

    /// The next (tag, payload) from the server, or None after a quiet second. Keeps the link alive.
    pub fn next_frame(&mut self) -> Result<Option<(u8, Vec<u8>)>> {
        let now = Instant::now();
        if now.duration_since(self.last_ping) >= Duration::from_secs(HEARTBEAT_S) {
            // last_stream_id_received (2) also tells the server what arrived, so it is not sent again.
            self.send(TAG_PING, &f_varint(2, self.received))?;
            self.last_ping = now;
            self.awaiting_ack_since.get_or_insert(now);
        }
        if self.awaiting_ack_since.is_some_and(|since| now.duration_since(since) > Duration::from_secs(HEARTBEAT_ACK_TIMEOUT_S)) {
            return Err(failure("no heartbeat answer in 60 s"));
        }
        let frame = match self.pop_frame()? {
            Some(frame) => frame,
            None => {
                self.fill(false)?;
                match self.pop_frame()? {
                    Some(frame) => frame,
                    None => return Ok(None),
                }
            }
        };
        let (tag, payload) = &frame;
        let fields = parse(payload);
        self.received += 1;
        self.awaiting_ack_since = None; // any packet proves the link is alive, as in Chrome
        self.last_heard = Some(Instant::now());
        match *tag {
            TAG_PING => self.send(TAG_ACK, &f_varint(2, self.received))?,
            TAG_CLOSE => return Err(failure("the push server sent Close")),
            TAG_DATA => {
                if fields.number(24) == Some(1.0) {
                    // immediate_ack
                    let iq = [f_varint(2, 1), f_text(3, ""), f_bytes(7, &[f_varint(1, 13), f_bytes(2, b"")].concat()),
                              f_varint(10, self.received)].concat();
                    self.send(TAG_IQ, &iq)?;
                }
                if fields.text(5).as_deref() == Some(CONTROL_CATEGORY) {
                    self.answer_idle_notification(&fields)?;
                }
            }
            _ => {}
        }
        Ok(Some(frame))
    }

    /// The server asks whether we are idle. Chrome answers false, so we stay a live client.
    fn answer_idle_notification(&mut self, fields: &Fields) -> Result<()> {
        if fields.all_bytes(7).any(|raw| parse(raw).text(1).as_deref() == Some("IdleNotification")) {
            let answer = [f_text(3, "gcm@android.com"), f_text(5, CONTROL_CATEGORY),
                          f_bytes(7, &[f_text(1, "IdleNotification"), f_text(2, "false")].concat()),
                          f_varint(11, self.received), f_varint(17, 0), f_varint(18, now() as u64)].concat();
            self.send(TAG_DATA, &answer)?;
        }
        Ok(())
    }
}
