//! The S2 cell token of a place, ported from topic.py (itself adapted from quake-alert-listener, MIT).

use std::sync::OnceLock;

const LOOKUP_BITS: u32 = 4;
const SWAP: usize = 1;
const INVERT: usize = 2;
const POS_TO_IJ: [[usize; 4]; 4] = [[0, 1, 3, 2], [0, 2, 3, 1], [3, 2, 0, 1], [3, 1, 0, 2]];
const POS_TO_ORIENTATION: [usize; 4] = [SWAP, 0, 0, SWAP | INVERT];

/// (from i,j to Hilbert position, and back), both with the orientation in the low 2 bits.
struct Lookup {
    pos: [usize; 1024],
    ij: [usize; 1024],
}

fn lookup() -> &'static Lookup {
    static TABLES: OnceLock<Lookup> = OnceLock::new();
    TABLES.get_or_init(|| {
        let mut tables = Lookup { pos: [0; 1024], ij: [0; 1024] };
        for orientation in 0..4 {
            fill_lookup(&mut tables, 0, 0, 0, orientation, 0, orientation);
        }
        tables
    })
}

fn fill_lookup(tables: &mut Lookup, level: u32, i: usize, j: usize, start: usize, position: usize, orientation: usize) {
    if level == LOOKUP_BITS {
        let ij = (i << LOOKUP_BITS) + j;
        tables.pos[(ij << 2) + start] = (position << 2) + orientation;
        tables.ij[(position << 2) + start] = (ij << 2) + orientation;
        return;
    }
    for (index, ij) in POS_TO_IJ[orientation].iter().enumerate() {
        fill_lookup(tables, level + 1, (i << 1) + (ij >> 1), (j << 1) + (ij & 1), start,
                    (position << 2) + index, orientation ^ POS_TO_ORIENTATION[index]);
    }
}

fn to_ij(coordinate: f64) -> u64 {
    let s = if coordinate >= 0.0 {
        0.5 * (1.0 + 3.0 * coordinate).sqrt()
    } else {
        1.0 - 0.5 * (1.0 - 3.0 * coordinate).sqrt()
    };
    ((f64::from(1u32 << 30) * s).floor().max(0.0) as u64).min((1 << 30) - 1)
}

/// The token of the S2 cell at `level`. Level 8 (about 38 km) is what Play Services subscribes to.
pub fn cell_token(lat: f64, lon: f64, level: u32) -> String {
    let phi = lat.clamp(-90.0, 90.0).to_radians();
    let theta = ((lon + 180.0).rem_euclid(360.0) - 180.0).to_radians();
    let point = [phi.cos() * theta.cos(), phi.cos() * theta.sin(), phi.sin()];
    let [x, y, z] = point;
    let mut face = 0;
    for axis in 1..3 {
        if point[axis].abs() > point[face].abs() {
            face = axis;
        }
    }
    if point[face] < 0.0 {
        face += 3;
    }
    let (u, v) = match face {
        0 => (y / x, z / x),
        1 => (-x / y, z / y),
        2 => (-x / z, -y / z),
        3 => (z / x, y / x),
        4 => (z / y, -x / y),
        _ => (-y / z, -x / z),
    };
    let (i, j) = (to_ij(u), to_ij(v));
    let table = &lookup().pos;
    let mut cell = (face as u64) << 60;
    let mut bits = face & SWAP;
    let mask = (1u64 << LOOKUP_BITS) - 1;
    for k in (0..8).rev() {
        bits += (((i >> (k * LOOKUP_BITS)) & mask) as usize) << (LOOKUP_BITS + 2);
        bits += (((j >> (k * LOOKUP_BITS)) & mask) as usize) << 2;
        bits = table[bits];
        cell |= ((bits >> 2) as u64) << (k * 2 * LOOKUP_BITS);
        bits &= SWAP | INVERT;
    }
    let leaf = cell.wrapping_mul(2).wrapping_add(1);
    let lowest_bit = 1u64 << (2 * (30 - level));
    let id = (leaf & lowest_bit.wrapping_neg()) | lowest_bit;
    format!("{id:016x}").trim_end_matches('0').to_string()
}

fn from_st(s: f64) -> f64 {
    if s >= 0.5 { (4.0 * s * s - 1.0) / 3.0 } else { (1.0 - 4.0 * (1.0 - s) * (1.0 - s)) / 3.0 }
}

/// A point near the middle of the cell a token names: the inverse of `cell_token`, enough to measure how far
/// apart two cells are. None for a token that is not hex.
pub fn cell_center(token: &str) -> Option<(f64, f64)> {
    if token.is_empty() || token.len() > 16 {
        return None;
    }
    let id = u64::from_str_radix(&format!("{token:0<16}"), 16).ok()?;
    let face = (id >> 61) as usize;
    if face > 5 {
        return None;
    }
    let table = &lookup().ij;
    let (mut i, mut j) = (0u64, 0u64);
    let mut bits = face & SWAP;
    for k in (0..8u32).rev() {
        // The top group holds 2 levels (30 = 7 * 4 + 2), the others 4.
        let levels = if k == 7 { 2 } else { LOOKUP_BITS };
        bits += (((id >> (k * 2 * LOOKUP_BITS + 1)) & ((1 << (2 * levels)) - 1)) as usize) << 2;
        bits = table[bits];
        i += ((bits >> (LOOKUP_BITS + 2)) as u64) << (k * LOOKUP_BITS);
        j += (((bits >> 2) & ((1 << LOOKUP_BITS) - 1)) as u64) << (k * LOOKUP_BITS);
        bits &= SWAP | INVERT;
    }
    let scale = f64::from(1u32 << 30);
    let (u, v) = (from_st((i as f64 + 0.5) / scale), from_st((j as f64 + 0.5) / scale));
    let (x, y, z) = match face {
        0 => (1.0, u, v),
        1 => (-u, 1.0, v),
        2 => (-u, -v, 1.0),
        3 => (-1.0, -v, -u),
        4 => (v, -1.0, -u),
        _ => (v, u, -1.0),
    };
    Some((z.atan2(x.hypot(y)).to_degrees(), y.atan2(x).to_degrees()))
}

pub fn distance_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let (phi1, phi2) = (lat1.to_radians(), lat2.to_radians());
    let a = ((lat2 - lat1).to_radians() / 2.0).sin().powi(2)
        + phi1.cos() * phi2.cos() * ((lon2 - lon1).to_radians() / 2.0).sin().powi(2);
    2.0 * 6371.0 * a.min(1.0).sqrt().asin()
}
