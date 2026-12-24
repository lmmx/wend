//! Reading a path back into a plan's slots.
//!
//! The search is `_match._candidates`: every split of the path among the parts and of
//! each segment among its pieces, with each field's text read by its format. A field's
//! reading is kept only if it renders to that text (`format`), and literals are compared,
//! so what is found renders to the path. The search stops at a second, different reading:
//! the path is ambiguous, and the reference evaluator lists its readings.
//!
//! Most steps have one way to go on, and `Search::run` takes those in a loop. It calls
//! itself only where there is a choice, and undoes what a choice bound before the next.

use crate::format::{Format, Readings};
use crate::path::canonical;
use crate::plan::{Head, Part, Piece, Plan};

/// A slot's value: an integer, or a range of the canonical path's text.
#[derive(Clone, Copy, Debug)]
pub enum Value {
    Unset,
    Int(i64),
    Text(usize, usize),
    /// The path ".", which an empty head or splice stands for without holding its text.
    Dot,
}

/// What a plan makes of one path.
#[derive(Debug, PartialEq)]
pub enum Outcome {
    NoMatch,
    /// One reading, in `Matcher::found`.
    Match,
    /// More than one reading.
    Ambiguous,
    /// An integer may be too large for its slot, so only the reference can say.
    TooLarge,
}

enum Flow {
    Continue,
    Stop,
}

/// Buffers for matching many paths with one plan.
#[derive(Default)]
pub struct Matcher {
    rebuilt: String,
    segments: Vec<(usize, usize)>,
    slots: Vec<Value>,
    bound: Vec<usize>,
    found: Vec<Value>,
    scratch: String,
}

pub struct Matched<'m> {
    pub outcome: Outcome,
    pub path: &'m str,
    pub values: &'m [Value],
}

impl Matched<'_> {
    pub fn text(&self, value: Value) -> &str {
        text_of(self.path, value)
    }
}

fn text_of(path: &str, value: Value) -> &str {
    match value {
        Value::Text(start, end) => &path[start..end],
        Value::Dot => ".",
        Value::Int(_) | Value::Unset => unreachable!("a str slot holds text"),
    }
}

fn same(path: &str, a: Value, b: Value) -> bool {
    match (a, b) {
        (Value::Int(a), Value::Int(b)) => a == b,
        (a, b) => text_of(path, a) == text_of(path, b),
    }
}

impl Matcher {
    pub fn read<'m>(&'m mut self, plan: &Plan, path: &'m str) -> Matched<'m> {
        let split = canonical(path, &mut self.rebuilt, &mut self.segments);
        self.slots.clear();
        self.slots.resize(plan.slots.len(), Value::Unset);
        self.bound.clear();
        self.found.clear();
        let mut search = Search {
            plan,
            path: split.path,
            segments: &self.segments,
            slots: &mut self.slots,
            bound: &mut self.bound,
            found: &mut self.found,
            scratch: &mut self.scratch,
            outcome: Outcome::NoMatch,
        };
        if !split.nul {
            // No rendering holds NUL (docs/SEMANTICS.md §3).
            search.head(split.anchor);
        }
        let outcome = search.outcome;
        Matched { outcome, path: split.path, values: &self.found }
    }
}

struct Search<'a> {
    plan: &'a Plan,
    path: &'a str,
    segments: &'a [(usize, usize)],
    slots: &'a mut [Value],
    /// The slots that hold a value, in the order they took it.
    bound: &'a mut Vec<usize>,
    found: &'a mut Vec<Value>,
    scratch: &'a mut String,
    outcome: Outcome,
}

/// How far the search has got: the next part and segment and, inside a template, the next
/// piece and where its text starts.
#[derive(Clone, Copy, Default)]
struct At {
    part: usize,
    segment: usize,
    piece: usize,
    pos: usize,
}

impl<'a> Search<'a> {
    fn head(&mut self, anchor: usize) {
        match &self.plan.head {
            Head::Relative if anchor == 0 => {
                self.run(At::default());
            }
            Head::Root(root) if self.path[..anchor] == **root => {
                self.run(At::default());
            }
            Head::Param { slot, absolute } if anchor > 0 || !absolute => {
                for k in self.plan.starts(0, 0, self.segments.len()) {
                    let value = match k {
                        0 if anchor == 0 => Value::Dot,
                        0 => Value::Text(0, anchor),
                        k => Value::Text(0, self.segments[k - 1].1),
                    };
                    let next = At { segment: k, ..At::default() };
                    if let Flow::Stop = self.branch(*slot, value, next) {
                        return;
                    }
                }
            }
            _ => {}
        }
    }

    /// Everything from `at` on, against the rest of the path.
    fn run(&mut self, mut at: At) -> Flow {
        let (plan, path) = (self.plan, self.path);
        loop {
            let Some(part) = plan.parts.get(at.part) else {
                return if at.segment == self.segments.len() {
                    self.emit()
                } else {
                    Flow::Continue
                };
            };
            let pieces = match part {
                Part::Splice { slot } => match self.splice(*slot, at) {
                    Ok(next) => {
                        at = next;
                        continue;
                    }
                    Err(flow) => return flow,
                },
                Part::Literal(text) => {
                    match self.segments.get(at.segment) {
                        Some(&(start, end))
                            if equal(&path.as_bytes()[start..end], text.as_bytes()) => {}
                        _ => return Flow::Continue,
                    }
                    at.part += 1;
                    at.segment += 1;
                    continue;
                }
                Part::Template(pieces) => pieces,
            };
            let Some(&(start, end)) = self.segments.get(at.segment) else {
                return Flow::Continue;
            };
            if at.piece == 0 {
                if &path[start..end] == ".." {
                    return Flow::Continue; // only a literal segment renders to ".."
                }
                at.pos = start;
            }
            let Some(piece) = pieces.get(at.piece) else {
                if at.pos != end {
                    return Flow::Continue;
                }
                at = At { part: at.part + 1, segment: at.segment + 1, piece: 0, pos: 0 };
                continue;
            };
            if let Piece::Literal(text) = piece {
                if !starts(&path.as_bytes()[at.pos..end], text.as_bytes()) {
                    return Flow::Continue;
                }
                at.pos += text.len();
                at.piece += 1;
                continue;
            }
            let next = pieces.get(at.piece + 1);
            // Where the field's text can stop: at the end of the segment if it is last,
            // before an occurrence of a literal after it, or anywhere before a field.
            let mut reach = end;
            let mut forced = false;
            if let Piece::Field { format: Format::Int(f), .. } = piece {
                reach = at.pos + f.reach(&path[at.pos..end]);
                forced = matches!(next, Some(Piece::Literal(l)) if f.stops_before(l));
            }
            if next.is_none() {
                if reach != end {
                    return Flow::Continue;
                }
                forced = true;
            }
            if forced {
                match self.field(piece, at, reach) {
                    Ok(next) => at = next,
                    Err(flow) => return flow,
                }
                continue;
            }
            let mut stop = at.pos;
            while stop <= reach {
                if let Some(Piece::Literal(text)) = next {
                    match find(&path.as_bytes()[stop..end], text.as_bytes()) {
                        Some(i) if stop + i <= reach => stop += i,
                        _ => break,
                    }
                }
                if path.is_char_boundary(stop) {
                    let mark = self.bound.len();
                    let flow = match self.field(piece, at, stop) {
                        Ok(next) => self.run(next),
                        Err(flow) => flow,
                    };
                    self.undo(mark);
                    if let Flow::Stop = flow {
                        return Flow::Stop;
                    }
                }
                stop += 1;
            }
            return Flow::Continue;
        }
    }

    /// Binds a splice from `at`: where to go on if its extent is forced, else what came
    /// of trying each.
    fn splice(&mut self, slot: usize, at: At) -> Result<At, Flow> {
        let from = at.segment;
        let ends = self.plan.starts(at.part + 1, from, self.segments.len());
        let forced = ends.start() == ends.end();
        let mut checked = from;
        for k in ends {
            while checked < k {
                let (start, end) = self.segments[checked];
                if &self.path[start..end] == ".." {
                    return Err(Flow::Continue);
                }
                checked += 1;
            }
            let value = if k == from {
                Value::Dot
            } else {
                Value::Text(self.segments[from].0, self.segments[k - 1].1)
            };
            let next = At { part: at.part + 1, segment: k, piece: 0, pos: 0 };
            if forced {
                return if self.bind(slot, value) { Ok(next) } else { Err(Flow::Continue) };
            }
            if let Flow::Stop = self.branch(slot, value, next) {
                return Err(Flow::Stop);
            }
        }
        Err(Flow::Continue)
    }

    /// Reads the text from `at` to `stop` as the field `piece`: where to go on if it has
    /// one value, else what came of trying each.
    #[inline]
    fn field(&mut self, piece: &Piece, at: At, stop: usize) -> Result<At, Flow> {
        let path = self.path;
        let text = &path[at.pos..stop];
        let next = At { piece: at.piece + 1, pos: stop, ..at };
        let (slot, ints) = match piece {
            Piece::Literal(_) => unreachable!("a literal is not a field"),
            Piece::Segment { slot } => {
                let ok =
                    !matches!(text, "" | "." | "..") && self.bind(*slot, Value::Text(at.pos, stop));
                return if ok { Ok(next) } else { Err(Flow::Continue) };
            }
            Piece::Field { slot, format: Format::Str(f) } => {
                // A reading is a part of `text`, so its place in the path is known.
                let place = |value: &str| {
                    let start = value.as_ptr() as usize - path.as_ptr() as usize;
                    Value::Text(start, start + value.len())
                };
                let readings = f.read(text, self.scratch);
                return self.each(*slot, readings, place, next);
            }
            Piece::Field { slot, format: Format::Int(f) } => (*slot, f.read(text, self.scratch)),
            Piece::Field { slot, format: Format::IntText(f) } => {
                (*slot, f.read_int(text, self.scratch))
            }
        };
        self.each(slot, ints, Value::Int, next)
    }

    #[inline]
    fn each<T>(
        &mut self,
        slot: usize,
        readings: Readings<T>,
        value: impl Fn(T) -> Value,
        next: At,
    ) -> Result<At, Flow> {
        match readings {
            Readings::None => {}
            Readings::One(v) => {
                if self.bind(slot, value(v)) {
                    return Ok(next);
                }
            }
            Readings::Many(all) => {
                for v in all {
                    if let Flow::Stop = self.branch(slot, value(v), next) {
                        return Err(Flow::Stop);
                    }
                }
            }
            Readings::TooLarge => {
                self.outcome = Outcome::TooLarge;
                return Err(Flow::Stop);
            }
        }
        Err(Flow::Continue)
    }

    /// Goes on from `next` with `slot` holding `value`, then forgets what that bound.
    fn branch(&mut self, slot: usize, value: Value, next: At) -> Flow {
        let mark = self.bound.len();
        let flow = if self.bind(slot, value) { self.run(next) } else { Flow::Continue };
        self.undo(mark);
        flow
    }

    /// Whether `slot` accepts `value`, and holds no other.
    #[inline]
    fn bind(&mut self, slot: usize, value: Value) -> bool {
        let held = self.slots[slot];
        if !matches!(held, Value::Unset) {
            return same(self.path, held, value);
        }
        let accepted = match value {
            Value::Int(v) => self.plan.slots[slot].accepts_int(v),
            text => self.plan.slots[slot].accepts_str(text_of(self.path, text)),
        };
        if accepted {
            self.slots[slot] = value;
            self.bound.push(slot);
        }
        accepted
    }

    fn undo(&mut self, mark: usize) {
        for slot in self.bound.drain(mark..) {
            self.slots[slot] = Value::Unset;
        }
    }

    fn emit(&mut self) -> Flow {
        if self.outcome == Outcome::NoMatch {
            self.outcome = Outcome::Match;
            self.found.extend_from_slice(self.slots);
        } else if !self.slots.iter().zip(&*self.found).all(|(a, b)| same(self.path, *a, *b)) {
            self.outcome = Outcome::Ambiguous;
            return Flow::Stop;
        }
        Flow::Continue
    }
}

/// `text.starts_with(lead)`. The literals of a path are short, and comparing them here
/// costs less than calling `memcmp` does.
fn starts(text: &[u8], lead: &[u8]) -> bool {
    text.len() >= lead.len() && text.iter().zip(lead).all(|(a, b)| a == b)
}

fn equal(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && starts(a, b)
}

/// `memmem` for the short texts of one segment, where preparing a searcher would cost
/// more than the search. `needle` is not empty.
fn find(text: &[u8], needle: &[u8]) -> Option<usize> {
    let mut from = 0;
    while let Some(i) = memchr::memchr(needle[0], &text[from..]) {
        if starts(&text[from + i..], needle) {
            return Some(from + i);
        }
        from += i + 1;
    }
    None
}
