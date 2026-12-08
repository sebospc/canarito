//! Protobuf with no schema, as topic.py reads it: Google's messages are not published, so
//! every field is read by number and a truncated message gives what was read so far.

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Value<'a> {
    Varint(u64),
    Fixed64([u8; 8]),
    Fixed32([u8; 4]),
    Bytes(&'a [u8]),
}

/// Every field in the order it came, repeated ones included.
#[derive(Debug, Default)]
pub struct Fields<'a>(pub Vec<(u64, Value<'a>)>);

pub fn varint(number: u64) -> Vec<u8> {
    let mut out = Vec::with_capacity(10);
    let mut rest = number;
    while rest > 0x7F {
        out.push((rest & 0x7F) as u8 | 0x80);
        rest >>= 7;
    }
    out.push(rest as u8);
    out
}

/// (value, next position), or None when the buffer ends inside the varint or it runs past 10 bytes.
pub fn read_varint(data: &[u8], start: usize) -> Option<(u64, usize)> {
    let mut value = 0u64;
    let mut position = start;
    for shift in (0..70).step_by(7) {
        let byte = *data.get(position)?;
        position += 1;
        value |= u64::from(byte & 0x7F).checked_shl(shift).unwrap_or(0);
        if byte & 0x80 == 0 {
            return Some((value, position));
        }
    }
    None
}

pub fn f_varint(tag: u64, value: u64) -> Vec<u8> {
    [varint(tag << 3), varint(value)].concat()
}

pub fn f_bytes(tag: u64, value: &[u8]) -> Vec<u8> {
    [varint(tag << 3 | 2), varint(value.len() as u64), value.to_vec()].concat()
}

pub fn f_text(tag: u64, value: &str) -> Vec<u8> {
    f_bytes(tag, value.as_bytes())
}

pub fn f_fixed64(tag: u64, value: u64) -> Vec<u8> {
    [varint(tag << 3 | 1), value.to_le_bytes().to_vec()].concat()
}

pub fn parse(data: &[u8]) -> Fields<'_> {
    let mut fields = Vec::new();
    let mut position = 0;
    while position < data.len() {
        let Some((key, after_key)) = read_varint(data, position) else { break };
        position = after_key;
        let value = match key & 7 {
            0 => {
                let Some((value, next)) = read_varint(data, position) else { break };
                position = next;
                Value::Varint(value)
            }
            1 => {
                let Some(raw) = data.get(position..position + 8) else { break };
                position += 8;
                Value::Fixed64(raw.try_into().unwrap())
            }
            5 => {
                let Some(raw) = data.get(position..position + 4) else { break };
                position += 4;
                Value::Fixed32(raw.try_into().unwrap())
            }
            2 => {
                let Some((size, start)) = read_varint(data, position) else { break };
                let Some(raw) = usize::try_from(size).ok().and_then(|size| data.get(start..start.checked_add(size)?))
                else {
                    break;
                };
                position = start + raw.len();
                Value::Bytes(raw)
            }
            _ => break,
        };
        fields.push((key >> 3, value));
    }
    Fields(fields)
}

impl<'a> Fields<'a> {
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn all(&self, tag: u64) -> impl Iterator<Item = Value<'a>> + '_ {
        self.0.iter().filter(move |(found, _)| *found == tag).map(|(_, value)| *value)
    }

    /// Every length-delimited value of a tag: repeated messages, strings or bytes.
    pub fn all_bytes(&self, tag: u64) -> impl Iterator<Item = &'a [u8]> + '_ {
        self.all(tag).filter_map(|value| match value {
            Value::Bytes(raw) => Some(raw),
            _ => None,
        })
    }

    pub fn bytes(&self, tag: u64) -> Option<&'a [u8]> {
        self.all_bytes(tag).next()
    }

    pub fn fixed64(&self, tag: u64) -> Option<u64> {
        self.all(tag).find_map(|value| match value {
            Value::Fixed64(raw) => Some(u64::from_le_bytes(raw)),
            _ => None,
        })
    }

    /// The nested message of a tag, empty when the tag is missing.
    pub fn message(&self, tag: u64) -> Fields<'a> {
        parse(self.bytes(tag).unwrap_or_default())
    }

    pub fn text(&self, tag: u64) -> Option<String> {
        self.bytes(tag).map(|raw| String::from_utf8_lossy(raw).into_owned())
    }

    /// A double, a float or a (signed) integer field as a number.
    pub fn number(&self, tag: u64) -> Option<f64> {
        self.all(tag).find_map(|value| match value {
            Value::Fixed64(raw) => Some(f64::from_le_bytes(raw)),
            Value::Fixed32(raw) => Some(f64::from(f32::from_le_bytes(raw))),
            Value::Varint(raw) => Some(raw as i64 as f64),
            Value::Bytes(_) => None,
        })
    }

    /// A protobuf Timestamp {1 seconds, 2 nanos} as epoch seconds; none when the seconds are 0 or missing.
    pub fn timestamp(&self, tag: u64) -> Option<f64> {
        let stamp = self.message(tag);
        let seconds = stamp.number(1).filter(|seconds| *seconds != 0.0)?;
        Some(seconds + stamp.number(2).unwrap_or(0.0) / 1e9)
    }
}
