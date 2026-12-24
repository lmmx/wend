//! A compiled path expression: a head, then parts, over typed slots.
//!
//! This is wend's normal form (`_expr.PathExpr`: a head, segments and splices) with each
//! parameter replaced by a slot whose type is fixed. A field keeps its conversion and
//! format spec, so a slot holds the *value* (`7`) and the plan knows its text (`0007`).

use crate::format::Format;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum SlotType {
    Int,
    Str,
}

/// The values a slot accepts, sorted, where its parameter declares `choices`.
#[derive(Clone, Debug)]
pub enum Choices {
    Int(Vec<i64>),
    Str(Vec<String>),
}

#[derive(Clone, Debug)]
pub struct Slot {
    pub name: String,
    pub kind: SlotType,
    pub choices: Option<Choices>,
}

impl Slot {
    pub fn accepts_int(&self, value: i64) -> bool {
        match &self.choices {
            None => true,
            Some(Choices::Int(all)) => all.binary_search(&value).is_ok(),
            Some(Choices::Str(_)) => false,
        }
    }

    pub fn accepts_str(&self, value: &str) -> bool {
        match &self.choices {
            None => true,
            Some(Choices::Str(all)) => all.binary_search_by(|c| c.as_str().cmp(value)).is_ok(),
            Some(Choices::Int(_)) => false,
        }
    }
}

#[derive(Clone, Debug)]
pub enum Piece {
    Literal(String),
    Field {
        slot: usize,
        format: Format,
    },
    /// A `str` parameter used as a segment (`root / split`): never "", "." or "..".
    Segment {
        slot: usize,
    },
}

#[derive(Clone, Debug)]
pub enum Part {
    Literal(String),
    /// One segment of a path, made of pieces.
    Template(Vec<Piece>),
    /// A `SubPath`: any number of segments, none of them "..".
    Splice {
        slot: usize,
    },
}

#[derive(Clone, Debug)]
pub enum Head {
    Relative,
    /// "/" or "//"
    Root(String),
    /// A path parameter: a prefix of the path, however long.
    Param {
        slot: usize,
        absolute: bool,
    },
}

#[derive(Clone, Debug)]
pub struct Plan {
    pub head: Head,
    pub parts: Vec<Part>,
    pub slots: Vec<Slot>,
    /// The number of segments that parts `i..` take at least, and whether that is
    /// exactly how many they take (no splice among them).
    rest: Vec<(usize, bool)>,
}

/// The most fields and splices in a plan. The search nests once for each that it has to
/// guess at, so this bounds the stack it takes; no path layout comes near it.
const MOST_FIELDS: usize = 256;

impl Plan {
    pub fn new(head: Head, parts: Vec<Part>, slots: Vec<Slot>) -> Result<Plan, String> {
        let fields = parts.iter().map(|part| match part {
            Part::Literal(_) => 0,
            Part::Splice { .. } => 1,
            Part::Template(pieces) => {
                pieces.iter().filter(|p| !matches!(p, Piece::Literal(_))).count()
            }
        });
        if fields.sum::<usize>() > MOST_FIELDS {
            return Err(format!("it has more than {MOST_FIELDS} fields"));
        }
        let mut used = vec![false; slots.len()];
        let mut mark = |slot: usize, kind: SlotType| match slots.get(slot) {
            Some(s) if s.kind == kind => {
                used[slot] = true;
                Ok(())
            }
            Some(s) => Err(format!("{:?} is read as two types", s.name)),
            None => Err(format!("there is no slot {slot}")),
        };
        if let Head::Param { slot, .. } = head {
            mark(slot, SlotType::Str)?;
        }
        for part in &parts {
            match part {
                Part::Literal(text) if text.is_empty() || text.contains('/') => {
                    return Err(format!("literal segment {text:?} is not one segment"));
                }
                Part::Literal(_) => {}
                Part::Splice { slot } => mark(*slot, SlotType::Str)?,
                Part::Template(pieces) => {
                    for piece in pieces {
                        match piece {
                            Piece::Literal(_) => {}
                            Piece::Segment { slot } => mark(*slot, SlotType::Str)?,
                            Piece::Field { slot, format: Format::Str(_) } => {
                                mark(*slot, SlotType::Str)?
                            }
                            Piece::Field { slot, .. } => mark(*slot, SlotType::Int)?,
                        }
                    }
                }
            }
        }
        if let Some(i) = used.iter().position(|u| !u) {
            return Err(format!("{:?} appears nowhere in the path", slots[i].name));
        }
        let mut rest = vec![(0, true); parts.len() + 1];
        for (i, part) in parts.iter().enumerate().rev() {
            let (n, exact) = rest[i + 1];
            rest[i] = match part {
                Part::Splice { .. } => (n, false),
                _ => (n + 1, exact),
            };
        }
        Ok(Plan { head, parts, slots, rest })
    }

    /// Where the parts from `i` on can start, in a path of `n` segments, at or after
    /// segment `from`.
    pub fn starts(&self, i: usize, from: usize, n: usize) -> std::ops::RangeInclusive<usize> {
        let (least, exact) = self.rest[i];
        match n.checked_sub(least) {
            Some(last) if last >= from => (if exact { last } else { from })..=last,
            #[allow(clippy::reversed_empty_ranges)]
            _ => 1..=0,
        }
    }
}
