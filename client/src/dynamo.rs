//! The few DynamoDB calls the listener needs, over the JSON API with SigV4: PutItem and DeleteItem with a
//! condition, and Query on one partition. No AWS SDK: rustls, ring and serde_json are already here.
//! Rows are plain JSON objects of strings, numbers, booleans and lists of strings; `to_attributes` and
//! `from_attributes` turn them into DynamoDB's typed form and back.

use crate::mcs::{http, now, Failure, Result};
use crate::sigv4::{amz_date, sign, Credentials};
use serde_json::{json, Map, Value};
use std::time::Duration;

pub type Item = Map<String, Value>;

/// The conditions the listener writes under. Each is one DynamoDB condition expression; the test fake
/// evaluates the same rules in Rust.
#[derive(Debug, Clone, PartialEq)]
pub enum Condition {
    /// The row does not exist yet: the first writer of an alert wins.
    Absent,
    /// A lease nobody holds: no row, or one past its `expires`, or one whose `heard` is older than `stale_before`.
    LeaseFree { now: f64, stale_before: f64 },
    /// The lease is still this run's.
    RunIs(String),
}

impl Condition {
    fn expression(&self) -> (&'static str, Item) {
        match self {
            Condition::Absent => ("attribute_not_exists(pk)", Item::new()),
            Condition::LeaseFree { now, stale_before } => (
                "attribute_not_exists(pk) OR expires < :now OR heard < :stale",
                [(":now".to_string(), json!(now)), (":stale".to_string(), json!(stale_before))].into_iter().collect()),
            Condition::RunIs(run_id) => ("run_id = :run", [(":run".to_string(), json!(run_id))].into_iter().collect()),
        }
    }

    /// The same rule on a row as it is now (None: no row). The fake table uses it.
    #[cfg(test)]
    pub fn holds(&self, row: Option<&Item>) -> bool {
        let number = |row: &Item, name: &str| row.get(name).and_then(Value::as_f64);
        match (self, row) {
            (_, None) => !matches!(self, Condition::RunIs(_)),
            (Condition::Absent, Some(_)) => false,
            (Condition::LeaseFree { now, stale_before }, Some(row)) =>
                number(row, "expires").is_some_and(|expires| expires < *now)
                    || number(row, "heard").is_some_and(|heard| heard < *stale_before),
            (Condition::RunIs(run_id), Some(row)) => row.get("run_id").and_then(Value::as_str) == Some(run_id),
        }
    }
}

/// What the listener needs from its table. The real one is `Dynamo`; tests use a map in memory.
pub trait Table: Send + Sync {
    /// Ok(false) when the condition did not hold and nothing was written.
    fn put(&self, item: &Item, condition: Option<&Condition>) -> Result<bool>;
    fn delete(&self, pk: &str, sk: &str, condition: Option<&Condition>) -> Result<bool>;
    /// Every row of one partition, expired ones included: the caller applies the `expires` rule.
    fn query(&self, pk: &str) -> Result<Vec<Item>>;
    /// `put` and `delete` with no retry: a run's last writes have seconds left, and each retry can wait 10 s.
    fn put_once(&self, item: &Item, condition: Option<&Condition>) -> Result<bool> {
        self.put(item, condition)
    }
    fn delete_once(&self, pk: &str, sk: &str, condition: Option<&Condition>) -> Result<bool> {
        self.delete(pk, sk, condition)
    }
}

pub struct Dynamo {
    pub table: String,
    endpoint: String,
    region: String,
    credentials: Credentials,
}

const CALL_TIMEOUT: Duration = Duration::from_secs(10);
const TRIES: u32 = 4;

impl Dynamo {
    /// `endpoint` None: the region's public endpoint. A local DynamoDB is given as http://127.0.0.1:PORT.
    pub fn new(table: String, region: String, endpoint: Option<String>, credentials: Credentials) -> Dynamo {
        let endpoint = endpoint.unwrap_or_else(|| format!("https://dynamodb.{region}.amazonaws.com"));
        Dynamo { table, endpoint, region, credentials }
    }

    /// One call; throttles and 5xx are tried again with a growing pause, as AWS asks of clients.
    fn call(&self, operation: &str, request: &Value, tries: u32) -> Result<std::result::Result<Value, String>> {
        let body = request.to_string();
        let host = self.endpoint.split("://").nth(1).unwrap_or("").split('/').next().unwrap_or("").to_string();
        let target = format!("DynamoDB_20120810.{operation}");
        let mut last: Failure = "no try made".into();
        for attempt in 0..tries {
            if attempt > 0 {
                std::thread::sleep(Duration::from_millis(100 << (2 * attempt)));
            }
            let headers = sign("POST", &[("content-type", "application/x-amz-json-1.0"), ("host", &host),
                                         ("x-amz-target", &target)],
                               body.as_bytes(), &self.credentials, &self.region, "dynamodb", &amz_date(now() as u64));
            let headers: Vec<(&str, &str)> = headers.iter().filter(|(name, _)| name != "host")
                .map(|(name, value)| (name.as_str(), value.as_str())).collect();
            let answer = match http("POST", &self.endpoint, &headers, body.as_bytes(), Some(CALL_TIMEOUT)) {
                Ok(answer) => answer,
                Err(error) => {
                    last = error;
                    continue;
                }
            };
            let parsed: Value = serde_json::from_slice(&answer.body).unwrap_or(Value::Null);
            if answer.status == 200 {
                return Ok(Ok(parsed));
            }
            // Only the error type: a message could quote a value, and an identity row holds a secret.
            let kind = parsed.get("__type").and_then(Value::as_str).unwrap_or("").rsplit('#').next().unwrap_or("").to_string();
            let retry = answer.status >= 500 || kind.contains("Throughput") || kind.contains("Throttling")
                || kind == "RequestLimitExceeded" || kind == "InternalServerError";
            if !retry {
                return Ok(Err(kind));
            }
            last = format!("DynamoDB {operation}: {} {kind}", answer.status).into();
        }
        Err(last)
    }

    fn conditional(&self, operation: &str, mut request: Map<String, Value>, condition: Option<&Condition>, tries: u32) -> Result<bool> {
        if let Some(condition) = condition {
            let (expression, values) = condition.expression();
            request.insert("ConditionExpression".into(), json!(expression));
            if !values.is_empty() {
                request.insert("ExpressionAttributeValues".into(), Value::Object(to_attributes(&values)));
            }
        }
        match self.call(operation, &Value::Object(request), tries)? {
            Ok(_) => Ok(true),
            Err(kind) if kind == "ConditionalCheckFailedException" => Ok(false),
            Err(kind) => Err(format!("DynamoDB {operation}: {kind}").into()),
        }
    }

    fn put_tries(&self, item: &Item, condition: Option<&Condition>, tries: u32) -> Result<bool> {
        let request = json!({"TableName": self.table, "Item": to_attributes(item)});
        self.conditional("PutItem", request.as_object().cloned().unwrap_or_default(), condition, tries)
    }

    fn delete_tries(&self, pk: &str, sk: &str, condition: Option<&Condition>, tries: u32) -> Result<bool> {
        let request = json!({"TableName": self.table, "Key": {"pk": {"S": pk}, "sk": {"S": sk}}});
        self.conditional("DeleteItem", request.as_object().cloned().unwrap_or_default(), condition, tries)
    }
}

impl Table for Dynamo {
    fn put(&self, item: &Item, condition: Option<&Condition>) -> Result<bool> {
        self.put_tries(item, condition, TRIES)
    }

    fn delete(&self, pk: &str, sk: &str, condition: Option<&Condition>) -> Result<bool> {
        self.delete_tries(pk, sk, condition, TRIES)
    }

    fn put_once(&self, item: &Item, condition: Option<&Condition>) -> Result<bool> {
        self.put_tries(item, condition, 1)
    }

    fn delete_once(&self, pk: &str, sk: &str, condition: Option<&Condition>) -> Result<bool> {
        self.delete_tries(pk, sk, condition, 1)
    }

    fn query(&self, pk: &str) -> Result<Vec<Item>> {
        let mut rows = Vec::new();
        let mut start: Option<Value> = None;
        loop {
            let mut request = json!({"TableName": self.table, "KeyConditionExpression": "pk = :pk",
                                     "ExpressionAttributeValues": {":pk": {"S": pk}}});
            if let Some(start) = start.take() {
                request["ExclusiveStartKey"] = start;
            }
            let answer = self.call("Query", &request, TRIES)?.map_err(|kind| format!("DynamoDB Query: {kind}"))?;
            for row in answer.get("Items").and_then(Value::as_array).into_iter().flatten() {
                rows.push(from_attributes(row.as_object().ok_or("DynamoDB Query: a row that is not an object")?));
            }
            match answer.get("LastEvaluatedKey") {
                Some(key) => start = Some(key.clone()),
                None => return Ok(rows),
            }
        }
    }
}

pub fn to_attributes(item: &Item) -> Map<String, Value> {
    item.iter().map(|(name, value)| (name.clone(), to_attribute(value))).collect()
}

fn to_attribute(value: &Value) -> Value {
    match value {
        Value::String(text) => json!({"S": text}),
        Value::Number(number) => json!({"N": number.to_string()}),
        Value::Bool(flag) => json!({"BOOL": flag}),
        Value::Array(list) => json!({"L": list.iter().map(to_attribute).collect::<Vec<_>>()}),
        Value::Null => json!({"NULL": true}),
        // ponytail: no nested maps in any row; store a JSON text instead (the alert and identity rows do).
        Value::Object(_) => json!({"S": value.to_string()}),
    }
}

pub fn from_attributes(row: &Map<String, Value>) -> Item {
    row.iter().map(|(name, value)| (name.clone(), from_attribute(value))).collect()
}

fn from_attribute(value: &Value) -> Value {
    let Some((kind, inner)) = value.as_object().and_then(|object| object.iter().next()) else { return Value::Null };
    match kind.as_str() {
        "S" => inner.clone(),
        "N" => inner.as_str().and_then(|text| serde_json::from_str::<serde_json::Number>(text).ok())
            .map_or(Value::Null, Value::Number),
        "BOOL" => inner.clone(),
        "L" => Value::Array(inner.as_array().into_iter().flatten().map(from_attribute).collect()),
        "SS" => inner.clone(),
        _ => Value::Null,
    }
}
