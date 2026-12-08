//! Google's alert batch, decoded field by field as topic.py does.

use crate::proto::{parse, Fields};
use crate::s2::distance_km;
use serde_json::{json, Value};

/// From strongest to weakest: the order `strongest_contour` ranks by.
pub const CONTOUR_MMI: [(i64, &str); 3] = [(1, "5+"), (2, "4"), (3, "3")];

#[derive(Debug, Clone, PartialEq)]
pub enum Area {
    Ring(Vec<(f64, f64)>),
    Circle { center: (f64, f64), radius_km: f64 },
}

#[derive(Debug, Clone, PartialEq)]
pub struct Contour {
    pub mmi: String,
    pub area: Area,
}

#[derive(Debug, Clone, Default)]
pub struct Quake {
    pub magnitude: Option<f64>,
    pub lat: Option<f64>,
    pub lon: Option<f64>,
    pub depth_km: Option<f64>,
    pub origin: Option<f64>,
    pub wave_speed_mps: Option<f64>,
    pub contours: Vec<Contour>,
}

#[derive(Debug, Clone)]
pub struct Alert {
    pub id: Option<String>,
    pub kind: String,
    pub mode: String,
    pub issued: Option<f64>,
    /// Present for an earthquake.
    pub quake: Option<Quake>,
    /// Weather and SOS alerts share the channel: their title and source are enough to count them.
    pub title: Option<String>,
    pub source: Option<String>,
}

fn round_to(value: f64, places: i32) -> f64 {
    let scale = 10f64.powi(places);
    (value * scale).round() / scale
}

fn label(table: &[(i64, &str)], code: Option<f64>, prefix: &str) -> String {
    let code = code.map(|code| code as i64);
    table.iter().find(|(known, _)| Some(*known) == code).map(|(_, name)| name.to_string())
        .unwrap_or_else(|| format!("{prefix}-{}", code.map_or("None".into(), |code| code.to_string())))
}

/// Every alert in one push payload (Google's AlertBatch).
pub fn decode_alerts(raw: &[u8]) -> Vec<Alert> {
    parse(raw).all_bytes(2).map(|alert| decode_alert(&parse(alert))).collect()
}

fn decode_alert(alert: &Fields) -> Alert {
    let header = alert.message(1);
    let quake = alert.message(14).message(1);
    let kind_code = alert.number(3);
    let kind = match kind_code.map(|code| code as i64) {
        Some(1) => "public_alert".to_string(),
        Some(2) => "sos_alert".to_string(),
        Some(5) => "earthquake".to_string(),
        _ if !quake.is_empty() => "earthquake".to_string(),
        other => format!("type-{}", other.map_or("None".into(), |code| code.to_string())),
    };
    // Mode 0 and a missing mode are both live, as `number(alert, 2) or 0` reads it in topic.py.
    let mode = label(&[(0, "live"), (1, "silent"), (2, "test"), (3, "live")], Some(alert.number(2).unwrap_or(0.0)), "mode");
    let mut decoded = Alert {
        id: header.text(3).or_else(|| header.text(1)),
        kind,
        mode,
        issued: header.timestamp(2),
        quake: None,
        title: None,
        source: None,
    };
    if quake.is_empty() {
        decoded.title = crisis_title(alert);
        decoded.source = alert.message(12).text(1);
    } else {
        let epicentre = quake.message(2);
        decoded.quake = Some(Quake {
            magnitude: quake.number(1).map(|magnitude| round_to(magnitude, 2)),
            lat: epicentre.number(1),
            lon: epicentre.number(2),
            depth_km: quake.number(3).filter(|depth| *depth != 0.0).map(|depth| round_to(depth / 1000.0, 1)),
            origin: quake.timestamp(4),
            wave_speed_mps: quake.number(5),
            contours: decode_contours(&alert.message(6)),
        });
    }
    decoded
}

fn crisis_title(alert: &Fields) -> Option<String> {
    let mut titles: Vec<(Option<String>, Option<String>)> = Vec::new();
    for raw in alert.all_bytes(9) {
        let localized = parse(raw);
        let title = localized.message(2).text(1).or_else(|| localized.message(3).text(2));
        let language = localized.text(1);
        // A dict in topic.py: a repeated language keeps its first place and its last title.
        match titles.iter_mut().find(|(known, _)| *known == language) {
            Some(entry) => entry.1 = title,
            None => titles.push((language, title)),
        }
    }
    let english = titles.iter().find(|(language, _)| language.as_deref() == Some("en"));
    english.or(titles.first()).and_then(|(_, title)| title.clone())
}

fn decode_contours(region: &Fields) -> Vec<Contour> {
    let mut contours = Vec::new();
    for raw in region.message(2).all_bytes(1) {
        let zone = parse(raw);
        let mmi = label(&CONTOUR_MMI, zone.number(1), "level");
        let ring: Vec<(f64, f64)> = zone.message(2).all_bytes(1).map(parse)
            .map(|vertex| (vertex.number(1).unwrap_or(f64::NAN), vertex.number(2).unwrap_or(f64::NAN)))
            .collect();
        if !ring.is_empty() {
            contours.push(Contour { mmi: mmi.clone(), area: Area::Ring(ring) });
        }
        let circle = zone.message(3);
        if !circle.is_empty() {
            let center = circle.message(1);
            contours.push(Contour {
                mmi,
                area: Area::Circle {
                    center: (center.number(1).unwrap_or(f64::NAN), center.number(2).unwrap_or(f64::NAN)),
                    radius_km: round_to(circle.number(2).unwrap_or(0.0) / 1000.0, 1),
                },
            });
        }
    }
    contours
}

pub fn inside(contour: &Contour, lat: f64, lon: f64) -> bool {
    match &contour.area {
        Area::Circle { center, radius_km } => distance_km(lat, lon, center.0, center.1) <= *radius_km,
        // ponytail: flat ray casting on lat/lon, as topic.py. Fine for rings a few hundred km wide away
        // from the poles and the date line; a spherical test if an alert area ever crosses either.
        Area::Ring(ring) => {
            let mut hit = false;
            for (index, &(lat1, lon1)) in ring.iter().enumerate() {
                let (lat2, lon2) = ring[(index + 1) % ring.len()];
                if (lat1 > lat) != (lat2 > lat) && lon < lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1) {
                    hit = !hit;
                }
            }
            hit
        }
    }
}

/// The highest intensity contour a place is inside, or None.
pub fn strongest_contour(alert: &Alert, lat: f64, lon: f64) -> Option<&'static str> {
    let contours = alert.quake.as_ref().map(|quake| quake.contours.as_slice()).unwrap_or_default();
    CONTOUR_MMI.iter().map(|(_, mmi)| *mmi)
        .find(|mmi| contours.iter().any(|contour| contour.mmi == *mmi && inside(contour, lat, lon)))
}

impl Alert {
    /// The same JSON object topic.py writes for an alert.
    pub fn to_json(&self) -> Value {
        let mut object = json!({"id": self.id, "kind": self.kind, "mode": self.mode, "issued": self.issued});
        match &self.quake {
            Some(quake) => {
                let contours: Vec<Value> = quake.contours.iter().map(|contour| match &contour.area {
                    Area::Ring(ring) => json!({"mmi": contour.mmi, "ring": ring.iter().map(|(lat, lon)| [lat, lon]).collect::<Vec<_>>()}),
                    Area::Circle { center, radius_km } => json!({"mmi": contour.mmi, "center": [center.0, center.1], "radius_km": radius_km}),
                }).collect();
                let extra = json!({"magnitude": quake.magnitude, "lat": quake.lat, "lon": quake.lon, "depth_km": quake.depth_km,
                                   "origin": quake.origin, "wave_speed_mps": quake.wave_speed_mps, "contours": contours});
                object.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            }
            None => {
                object["title"] = json!(self.title);
                object["source"] = json!(self.source);
            }
        }
        object
    }
}
