//! AWS Signature Version 4 for one POST to "/" with no query string: all the DynamoDB JSON API needs.
//! ring's HMAC and SHA-256, already in the crate, so no AWS SDK. Checked against AWS's published test suite
//! (tests.rs, `sigv4_*`).

use ring::{digest, hmac};

pub struct Credentials {
    pub access_key_id: String,
    pub secret_access_key: String,
    /// A Lambda's role credentials always carry one.
    pub session_token: Option<String>,
}

impl Credentials {
    /// What Lambda puts in every function's environment for its role.
    pub fn from_env() -> Option<Credentials> {
        Some(Credentials {
            access_key_id: std::env::var("AWS_ACCESS_KEY_ID").ok()?,
            secret_access_key: std::env::var("AWS_SECRET_ACCESS_KEY").ok()?,
            session_token: std::env::var("AWS_SESSION_TOKEN").ok().filter(|token| !token.is_empty()),
        })
    }
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn sha256_hex(data: &[u8]) -> String {
    hex(digest::digest(&digest::SHA256, data).as_ref())
}

fn hmac_sha256(key: &[u8], data: &str) -> Vec<u8> {
    hmac::sign(&hmac::Key::new(hmac::HMAC_SHA256, key), data.as_bytes()).as_ref().to_vec()
}

/// `amz_date` is "YYYYMMDDTHHMMSSZ". `headers` are the ones to sign besides x-amz-date and the token, which
/// this adds. Returns every header to send, Authorization last.
pub fn sign(method: &str, headers: &[(&str, &str)], body: &[u8], credentials: &Credentials, region: &str,
            service: &str, amz_date: &str) -> Vec<(String, String)> {
    let mut signed: Vec<(String, String)> = headers.iter()
        .map(|(name, value)| (name.to_ascii_lowercase(), value.trim().to_string())).collect();
    signed.push(("x-amz-date".into(), amz_date.into()));
    if let Some(token) = &credentials.session_token {
        signed.push(("x-amz-security-token".into(), token.clone()));
    }
    signed.sort();
    let canonical_headers: String = signed.iter().map(|(name, value)| format!("{name}:{value}\n")).collect();
    let signed_names = signed.iter().map(|(name, _)| name.as_str()).collect::<Vec<_>>().join(";");
    let canonical_request = format!("{method}\n/\n\n{canonical_headers}\n{signed_names}\n{}", sha256_hex(body));
    let day = &amz_date[..8];
    let scope = format!("{day}/{region}/{service}/aws4_request");
    let string_to_sign = format!("AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{}", sha256_hex(canonical_request.as_bytes()));
    let key = [day, region, service, "aws4_request"].iter()
        .fold(format!("AWS4{}", credentials.secret_access_key).into_bytes(), |key, part| hmac_sha256(&key, part));
    let signature = hex(&hmac_sha256(&key, &string_to_sign));
    signed.push(("authorization".into(), format!(
        "AWS4-HMAC-SHA256 Credential={}/{scope}, SignedHeaders={signed_names}, Signature={signature}",
        credentials.access_key_id)));
    signed
}

/// "YYYYMMDDTHHMMSSZ" for a Unix time, UTC.
pub fn amz_date(unix_seconds: u64) -> String {
    let (days, rest) = (unix_seconds / 86400, unix_seconds % 86400);
    let (year, month, day) = civil(days as i64);
    format!("{year:04}{month:02}{day:02}T{:02}{:02}{:02}Z", rest / 3600, rest % 3600 / 60, rest % 60)
}

/// Civil date from days since 1970 (Howard Hinnant's algorithm).
pub fn civil(days: i64) -> (i64, i64, i64) {
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let day_of_era = z - era * 146097;
    let year_of_era = (day_of_era - day_of_era / 1460 + day_of_era / 36524 - day_of_era / 146096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_index = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_index + 2) / 5 + 1;
    let month = if month_index < 10 { month_index + 3 } else { month_index - 9 };
    (year_of_era + era * 400 + i64::from(month <= 2), month, day)
}
