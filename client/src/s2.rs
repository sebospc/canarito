//! The S2 cell token of a place, ported from topic.py (itself adapted from quake-alert-listener, MIT).

use std::sync::OnceLock;

const LOOKUP_BITS: u32 = 4;
const SWAP: usize = 1;
const INVERT: usize = 2;
const POS_TO_IJ: [[usize; 4]; 4] = [[0, 1, 3, 2], [0, 2, 3, 1], [3, 2, 0, 1], [3, 1, 0, 2]];
const POS_TO_ORIENTATION: [usize; 4] = [SWAP, 0, 0, SWAP | INVERT];

fn lookup_pos() -> &'static [usize; 1024] {
    static TABLE: OnceLock<[usize; 1024]> = OnceLock::new();
    TABLE.get_or_init(|| {
        let mut table = [0; 1024];
        for orientation in 0..4 {
            fill_lookup(&mut table, 0, 0, 0, orientation, 0, orientation);
        }
        table
    })
}

fn fill_lookup(table: &mut [usize; 1024], level: u32, i: usize, j: usize, start: usize, position: usize, orientation: usize) {
    if level == LOOKUP_BITS {
        table[(((i << LOOKUP_BITS) + j) << 2) + start] = (position << 2) + orientation;
        return;
    }
    for (index, ij) in POS_TO_IJ[orientation].iter().enumerate() {
        fill_lookup(table, level + 1, (i << 1) + (ij >> 1), (j << 1) + (ij & 1), start,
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
    let table = lookup_pos();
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

pub fn distance_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let (phi1, phi2) = (lat1.to_radians(), lat2.to_radians());
    let a = ((lat2 - lat1).to_radians() / 2.0).sin().powi(2)
        + phi1.cos() * phi2.cos() * ((lon2 - lon1).to_radians() / 2.0).sin().powi(2);
    2.0 * 6371.0 * a.min(1.0).sqrt().asin()
}
