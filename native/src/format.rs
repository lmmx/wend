//! CPython's format-spec mini-language for `int` and `str`: rendering a value, and
//! reading every value that a text could be the rendering of.
//!
//! The reading is `wend._spec.invert`'s: candidates come from every way `format` could
//! have padded the text, and each is kept only if it renders back to the text. A spec
//! that Python rejects for the type, or that this module does not reproduce, is refused
//! when the plan is built (`Format::parse`), so nothing here guesses.

use std::fmt::Write;

/// The values of one field's text. A text has one reading unless its padding could
/// belong to the value, so the common cases do not allocate.
#[derive(Debug, PartialEq)]
pub enum Readings<T> {
    None,
    One(T),
    Many(Vec<T>),
    /// An integer too large for `i64`: only the reference evaluator can say.
    TooLarge,
}

impl<T: PartialEq> Readings<T> {
    fn push(&mut self, value: T) {
        match self {
            Readings::None => *self = Readings::One(value),
            Readings::One(first) if *first == value => {}
            Readings::One(_) => {
                let Readings::One(first) = std::mem::replace(self, Readings::None) else {
                    unreachable!()
                };
                *self = Readings::Many(vec![first, value]);
            }
            Readings::Many(all) if all.contains(&value) => {}
            Readings::Many(all) => all.push(value),
            Readings::TooLarge => {}
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Align {
    Left,
    Right,
    Center,
    /// `=`: between an integer's sign and prefix and its digits.
    Sign,
}

#[derive(Clone, Debug)]
struct Padding {
    fill: char,
    align: Align,
    width: usize,
}

#[derive(Clone, Debug)]
pub struct IntFormat {
    pad: Padding,
    /// What a number that is not negative starts with: nothing, `+` or a space.
    plus: &'static str,
    prefix: &'static str,
    separator: Option<u8>,
    base: u8,
    upper: bool,
    /// The most that one more digit can follow without overflowing a `u64`.
    most: u64,
    /// Whether every rendering is a sign, then digits, with zeros before them up to the
    /// width: `d`, `04d`, `+05x`.
    plain: bool,
    /// The bytes that a rendering can hold; after its sign, where it is plain.
    bytes: Box<[bool; 256]>,
}

#[derive(Clone, Debug)]
pub struct StrFormat {
    pad: Padding,
    precision: Option<usize>,
}

/// How a field's value becomes text. The variant fixes the type of the value.
#[derive(Clone, Debug)]
pub enum Format {
    /// An `int` under an integer spec: `{idx:04d}`.
    Int(IntFormat),
    /// An `int` converted to a `str` first: `{idx!s:>4}`.
    IntText(StrFormat),
    /// A `str`, with or without `!s`: `{name:<8}`.
    Str(StrFormat),
}

/// Wider fields than any path has: refused, so that no width is ever allocated blindly.
const MAX_WIDTH: usize = 1 << 16;

struct Spec {
    fill: Option<char>,
    align: Option<Align>,
    sign: Option<char>,
    z: bool,
    alt: bool,
    zero: bool,
    width: usize,
    grouping: Option<u8>,
    precision: Option<usize>,
    kind: Option<char>,
}

impl Spec {
    /// `[[fill]align][sign][z][#][0][width][grouping][.precision][type]`
    fn parse(text: &str) -> Result<Spec, String> {
        let refused = || format!("format spec {text:?} is not read natively");
        let chars: Vec<char> = text.chars().collect();
        let align_of = |c: Option<&char>| match c {
            Some('<') => Some(Align::Left),
            Some('>') => Some(Align::Right),
            Some('^') => Some(Align::Center),
            Some('=') => Some(Align::Sign),
            _ => None,
        };
        let mut i = 0;
        let (mut fill, mut align) = (None, None);
        if let Some(a) = align_of(chars.get(1)) {
            (fill, align, i) = (Some(chars[0]), Some(a), 2);
        } else if let Some(a) = align_of(chars.first()) {
            (align, i) = (Some(a), 1);
        }
        let flag = |i: &mut usize, c: char| {
            let hit = chars.get(*i) == Some(&c);
            *i += usize::from(hit);
            hit
        };
        let number = |i: &mut usize| -> Result<Option<usize>, String> {
            let start = *i;
            let mut n = 0usize;
            while let Some(d) = chars.get(*i).and_then(|c| c.to_digit(10)) {
                n = n * 10 + d as usize;
                if n > MAX_WIDTH {
                    return Err(refused());
                }
                *i += 1;
            }
            Ok((*i > start).then_some(n))
        };
        let sign = ['-', '+', ' '].into_iter().find(|c| flag(&mut i, *c));
        let z = flag(&mut i, 'z');
        let alt = flag(&mut i, '#');
        let zero = flag(&mut i, '0');
        let width = number(&mut i)?.unwrap_or(0);
        let grouping = [',', '_'].into_iter().find(|c| flag(&mut i, *c)).map(|c| c as u8);
        let precision =
            if flag(&mut i, '.') { Some(number(&mut i)?.ok_or_else(refused)?) } else { None };
        let kind = chars.get(i).copied();
        if i + usize::from(kind.is_some()) != chars.len() {
            return Err(refused());
        }
        Ok(Spec { fill, align, sign, z, alt, zero, width, grouping, precision, kind })
    }

    /// The fill and alignment, defaulted as CPython defaults them (`Spec.padding`).
    fn padding(&self, numeric: bool) -> Padding {
        let (fill, default) = match (self.fill, self.zero, numeric) {
            (None, true, true) => ('0', Align::Sign),
            (None, true, false) => ('0', Align::Left),
            (fill, _, true) => (fill.unwrap_or(' '), Align::Right),
            (fill, _, false) => (fill.unwrap_or(' '), Align::Left),
        };
        Padding { fill, align: self.align.unwrap_or(default), width: self.width }
    }
}

impl Format {
    /// The format of an `int` (else a `str`) field, or why it has none here.
    pub fn parse(int: bool, conversion: Option<&str>, spec: &str) -> Result<Format, String> {
        let s = Spec::parse(spec)?;
        match (int, conversion) {
            (true, None) => s.int(spec).map(Format::Int),
            (true, Some("s")) => s.str(spec).map(Format::IntText),
            (false, None | Some("s")) => s.str(spec).map(Format::Str),
            (_, Some(c)) => Err(format!("conversion !{c} is not read natively")),
        }
    }
}

impl Spec {
    fn int(&self, text: &str) -> Result<IntFormat, String> {
        let (base, prefix, upper) = match self.kind {
            None | Some('d') => (10, "", false),
            Some('b') => (2, "0b", false),
            Some('o') => (8, "0o", false),
            Some('x') => (16, "0x", false),
            Some('X') => (16, "0X", true),
            _ => return Err(format!("format spec {text:?} is not read natively on an int")),
        };
        if self.z || self.precision.is_some() || (self.grouping == Some(b',') && base != 10) {
            return Err(format!("format spec {text:?} is not one an int takes"));
        }
        let pad = self.padding(true);
        let plus = match self.sign {
            Some('+') => "+",
            Some(' ') => " ",
            _ => "",
        };
        let prefix = if self.alt { prefix } else { "" };
        let digits = if upper { "0123456789ABCDEF" } else { "0123456789abcdef" };
        // A fill outside ASCII is rare, so any byte outside it may then be part of one.
        let mut bytes = Box::new([false; 256]);
        bytes[128..].fill(!pad.fill.is_ascii() && pad.width > 0);
        let zeros = pad.fill == '0' && pad.align == Align::Sign;
        let plain = self.grouping.is_none() && prefix.is_empty() && (pad.width == 0 || zeros);
        let signs = if plain { ["", ""] } else { ["-", plus] };
        for text in [&digits[..usize::from(base)], prefix, signs[0], signs[1]] {
            text.bytes().for_each(|b| bytes[usize::from(b)] = true);
        }
        if let Some(b) = self.grouping {
            bytes[usize::from(b)] = true;
        }
        if pad.fill.is_ascii() && pad.width > 0 {
            bytes[pad.fill as usize] = true;
        }
        let most = (u64::MAX - u64::from(base - 1)) / u64::from(base);
        Ok(IntFormat {
            pad,
            plus,
            prefix,
            separator: self.grouping,
            base,
            upper,
            most,
            plain,
            bytes,
        })
    }

    fn str(&self, text: &str) -> Result<StrFormat, String> {
        let pad = self.padding(false);
        if !matches!(self.kind, None | Some('s'))
            || self.sign.is_some()
            || self.z
            || self.alt
            || self.grouping.is_some()
            || pad.align == Align::Sign
        {
            return Err(format!("format spec {text:?} is not one a str takes"));
        }
        Ok(StrFormat { pad, precision: self.precision })
    }
}

/// `text.strip_prefix(lead)`, without comparing an empty `lead`: its pointer dangles, and
/// glibc's AVX-512 `memcmp` reads (and masks out) what it points at, which stalls for
/// 100 ns where that is unmapped.
fn strip<'t>(text: &'t str, lead: &str) -> Option<&'t str> {
    if lead.is_empty() { Some(text) } else { text.strip_prefix(lead) }
}

fn char_len(text: &str) -> usize {
    if text.is_ascii() { text.len() } else { text.chars().count() }
}

impl Padding {
    /// `head + body`, padded; `=` pads between the two.
    fn render(&self, head: &str, body: &str, out: &mut String) {
        let missing = self.width.saturating_sub(char_len(head) + char_len(body));
        let (before, between, after) = match self.align {
            Align::Left => (0, 0, missing),
            Align::Right => (missing, 0, 0),
            Align::Center => (missing / 2, 0, missing - missing / 2),
            Align::Sign => (0, missing, 0),
        };
        let fill = |n: usize, out: &mut String| out.extend(std::iter::repeat_n(self.fill, n));
        fill(before, out);
        out.push_str(head);
        fill(between, out);
        out.push_str(body);
        fill(after, out);
    }

    /// Whether `format` could have padded `text`: it pads to exactly the width.
    fn pads(&self, text: &str) -> bool {
        self.width != 0 && char_len(text) == self.width
    }

    /// Calls `read` with each text that padding on the outside could have made `text`
    /// (`wend._spec.unpad`), given that `pads(text)`.
    fn unpad<'t>(&self, text: &'t str, mut read: impl FnMut(&'t str)) {
        let size = self.fill.len_utf8();
        let run = |body: &str, left: bool| {
            let rest = if left {
                body.trim_start_matches(self.fill)
            } else {
                body.trim_end_matches(self.fill)
            };
            (body.len() - rest.len()) / size
        };
        match self.align {
            Align::Left => {
                (0..=run(text, false)).for_each(|k| read(&text[..text.len() - k * size]))
            }
            Align::Right => (0..=run(text, true)).for_each(|k| read(&text[k * size..])),
            Align::Center => {
                let (lead, trail) = (run(text, true), run(text, false));
                for p in 0..=self.width {
                    let (left, right) = (p / 2, p - p / 2);
                    if left > lead || right > trail || p * size > text.len() {
                        break;
                    }
                    read(&text[left * size..text.len() - right * size]);
                }
            }
            Align::Sign => read(text),
        }
    }
}

impl IntFormat {
    pub fn render(&self, value: i64, out: &mut String) {
        let mut digits = [0u8; 64];
        let mut at = digits.len();
        let mut rest = value.unsigned_abs();
        loop {
            let d = (rest % u64::from(self.base)) as u8;
            at -= 1;
            digits[at] = match d {
                0..=9 => b'0' + d,
                _ if self.upper => b'A' + d - 10,
                _ => b'a' + d - 10,
            };
            rest /= u64::from(self.base);
            if rest == 0 {
                break;
            }
        }
        let digits = std::str::from_utf8(&digits[at..]).expect("digits are ASCII");
        let sign = if value < 0 { "-" } else { self.plus };
        let mut head = String::new();
        let head = match (sign, self.prefix) {
            (s, "") => s,
            ("", p) => p,
            (s, p) => {
                head.push_str(s);
                head.push_str(p);
                &head
            }
        };
        let Some(separator) = self.separator else {
            return self.pad.render(head, digits, out);
        };
        let size = if self.base == 10 { 3 } else { 4 };
        let mut count = digits.len();
        if self.pad.fill == '0' && self.pad.align == Align::Sign {
            // Zero padding goes inside the grouping: the fewest digits whose grouped
            // form fills the width, never starting with a separator.
            let room = self.pad.width.saturating_sub(head.len()).max(1) - 1;
            let (groups, over) = (room / (size + 1), room % (size + 1));
            let need = if over < size { groups * size + over + 1 } else { (groups + 1) * size + 1 };
            count = count.max(need);
        }
        let mut grouped = String::with_capacity(count + count / size);
        for i in (0..count).rev() {
            let from_end = digits.len().checked_sub(i + 1);
            grouped.push(from_end.map_or('0', |j| digits.as_bytes()[j] as char));
            if i > 0 && i % size == 0 {
                grouped.push(separator as char);
            }
        }
        self.pad.render(head, &grouped, out)
    }

    /// Every `i64` that renders to `text`. `scratch` is only for speed.
    pub fn read(&self, text: &str, scratch: &mut String) -> Readings<i64> {
        if self.plain {
            return self.read_plain(text);
        }
        self.read_padded(text, scratch)
    }

    /// `read` for a plain format, without rendering. A number has one spelling at each
    /// length: its digits, after as many zeros as make up the width. So a text is what
    /// the number it spells renders to if its sign is right, it is as long as the width,
    /// and it starts with a zero only to reach the width, or for 0 itself.
    fn read_plain(&self, text: &str) -> Readings<i64> {
        let negative = text.starts_with('-');
        let Some(digits) = strip(text, if negative { "-" } else { self.plus }) else {
            return Readings::None;
        };
        if text.len() < self.pad.width
            || (digits.starts_with('0') && digits.len() > 1 && text.len() != self.pad.width)
        {
            return Readings::None;
        }
        match self.parse_digits(digits, negative) {
            Parsed::Value(0) if negative => Readings::None,
            Parsed::Value(v) => Readings::One(v),
            Parsed::TooLarge => Readings::TooLarge,
            Parsed::No => Readings::None,
        }
    }

    fn read_padded(&self, text: &str, scratch: &mut String) -> Readings<i64> {
        let mut out = Readings::None;
        let mut large = false;
        let mut consider = |core: &str| match self.parse(core) {
            Parsed::Value(v) => {
                scratch.clear();
                self.render(v, scratch);
                if scratch == text {
                    out.push(v);
                }
            }
            Parsed::TooLarge => large = true,
            Parsed::No => {}
        };
        if !self.pad.pads(text) {
            consider(text);
        } else {
            match (self.pad.fill, self.pad.align) {
                // Zeros after the sign: every reading is the same integer.
                ('0', Align::Sign) => consider(text),
                (_, Align::Sign) => self.unpad_after_sign(text, &mut consider),
                _ => self.pad.unpad(text, &mut consider),
            }
        }
        if large { Readings::TooLarge } else { out }
    }

    /// `=` padding sits after the sign and prefix, whose characters the fill may repeat.
    fn unpad_after_sign(&self, text: &str, consider: &mut impl FnMut(&str)) {
        consider(text);
        let signed = usize::from(text.starts_with(['-', '+', ' ']));
        let mut core = String::with_capacity(text.len());
        for sign in 0..=signed {
            for prefix in ["", self.prefix] {
                let Some(body) = strip(&text[sign..], prefix) else { continue };
                let head = &text[..sign + prefix.len()];
                let mut rest = body;
                while let Some(next) = rest.strip_prefix(self.pad.fill) {
                    rest = next;
                    core.clear();
                    core.push_str(head);
                    core.push_str(rest);
                    consider(&core);
                }
            }
        }
    }

    /// The integer `core` spells, ignoring leading zeros and where separators fall:
    /// rendering decides whether it is spelled as this format would.
    fn parse(&self, core: &str) -> Parsed {
        let (negative, rest) = match core.as_bytes().first() {
            Some(b'-') => (true, &core[1..]),
            Some(b'+' | b' ') => (false, &core[1..]),
            _ => (false, core),
        };
        match strip(rest, self.prefix) {
            Some(digits) => self.parse_digits(digits, negative),
            None => Parsed::No,
        }
    }

    fn parse_digits(&self, digits: &str, negative: bool) -> Parsed {
        let (mut value, mut any, mut large) = (0u64, false, false);
        for &c in digits.as_bytes() {
            if Some(c) == self.separator {
                continue;
            }
            let d = match c {
                b'0'..=b'9' => c - b'0',
                b'a'..=b'f' if !self.upper => c - b'a' + 10,
                b'A'..=b'F' if self.upper => c - b'A' + 10,
                _ => return Parsed::No,
            };
            if d >= self.base {
                return Parsed::No;
            }
            any = true;
            large |= value > self.most;
            value = value.wrapping_mul(u64::from(self.base)).wrapping_add(u64::from(d));
        }
        if !any {
            return Parsed::No;
        }
        let limit = i64::MAX as u64 + u64::from(negative);
        if large || value > limit {
            Parsed::TooLarge
        } else if negative {
            Parsed::Value((value as i64).wrapping_neg())
        } else {
            Parsed::Value(value as i64)
        }
    }

    /// How far a field starting at the head of `text` could reach: up to the first byte
    /// that no rendering holds there.
    pub fn reach(&self, text: &str) -> usize {
        let bytes = text.as_bytes();
        let sign = match bytes.first() {
            Some(b'-') => 1,
            Some(b) if self.plus.as_bytes().first() == Some(b) => 1,
            _ => 0,
        };
        let rest = &bytes[sign..];
        sign + rest.iter().position(|b| !self.bytes[usize::from(*b)]).unwrap_or(rest.len())
    }

    /// Whether a field that `next` follows always stops where it `reach`es: `next` cannot
    /// start on a byte that the field holds. It could on the field's sign, but then the
    /// field would have no digits, and no integer renders to that.
    pub fn stops_before(&self, next: &str) -> bool {
        next.bytes().next().is_some_and(|b| !self.bytes[usize::from(b)])
    }
}

enum Parsed {
    Value(i64),
    TooLarge,
    No,
}

impl StrFormat {
    pub fn render(&self, value: &str, out: &mut String) {
        self.pad.render("", self.truncate(value), out)
    }

    fn truncate<'t>(&self, value: &'t str) -> &'t str {
        match self.precision {
            Some(p) => value.char_indices().nth(p).map_or(value, |(i, _)| &value[..i]),
            None => value,
        }
    }

    fn renders(&self, value: &str, text: &str, scratch: &mut String) -> bool {
        scratch.clear();
        self.render(value, scratch);
        scratch == text
    }

    /// The parts of `text` that render to it, as `str` values.
    pub fn read<'t>(&self, text: &'t str, scratch: &mut String) -> Readings<&'t str> {
        if self.pad.width == 0 && self.precision.is_none() {
            return Readings::One(text);
        }
        let mut out = Readings::None;
        let mut consider = |core: &'t str| {
            if self.renders(core, text, scratch) {
                out.push(core);
            }
        };
        if self.pad.pads(text) {
            self.pad.unpad(text, consider);
        } else {
            consider(text);
        }
        out
    }

    /// The integers whose `str` renders to `text`.
    pub fn read_int(&self, text: &str, scratch: &mut String) -> Readings<i64> {
        let mut out = Readings::None;
        let mut large = false;
        let mut decimal = String::new();
        let mut consider = |core: &str| {
            let digits = core.strip_prefix('-').unwrap_or(core);
            if digits.is_empty() || !digits.bytes().all(|c| c.is_ascii_digit()) {
                return;
            }
            let Ok(v) = core.parse::<i64>() else {
                large = true;
                return;
            };
            decimal.clear();
            write!(decimal, "{v}").expect("writing to a String");
            if self.renders(&decimal, text, scratch) {
                out.push(v);
            }
        };
        if self.pad.pads(text) {
            self.pad.unpad(text, consider);
        } else {
            consider(text);
        }
        if large { Readings::TooLarge } else { out }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn int(spec: &str) -> IntFormat {
        match Format::parse(true, None, spec) {
            Ok(Format::Int(f)) => f,
            other => panic!("{spec:?}: {other:?}"),
        }
    }

    fn rendered(spec: &str, value: i64) -> String {
        let mut out = String::new();
        int(spec).render(value, &mut out);
        out
    }

    #[test]
    fn integers_render_as_cpython_renders_them() {
        // Each from `format(value, spec)` on CPython 3.14.
        for (spec, value, want) in [
            ("", 7, "7"),
            ("04d", -7, "-007"),
            ("+05x", 255, "+00ff"),
            ("#010X", -255, "-0X00000FF"),
            ("08,", 1234, "0,001,234"),
            ("012_b", 5, "00_0000_0101"),
            ("x=+6d", 42, "+xxx42"),
            ("_^7d", 42, "__42___"),
            ("d", i64::MIN, "-9223372036854775808"),
            ("b", i64::MIN, "-1000000000000000000000000000000000000000000000000000000000000000"),
        ] {
            assert_eq!(rendered(spec, value), want, "{spec:?}");
        }
    }

    /// `read_plain` decides without rendering. It must agree with reading by rendering, on
    /// every text over an alphabet that has digits, both signs, zeros and a letter.
    #[test]
    fn plain_formats_read_what_renders() {
        let alphabet = ['0', '1', '9', 'a', 'f', '-', '+', ' ', '_'];
        let mut texts = vec![String::new()];
        for from in [0, 1, 10, 91, 820] {
            let last: Vec<_> = texts[from..].to_vec();
            texts.extend(last.iter().flat_map(|t| alphabet.map(|c| format!("{t}{c}"))));
        }
        texts.sort();
        texts.dedup();
        assert_eq!(texts.len(), 1 + 9 + 81 + 729 + 6561 + 59049);
        let mut scratch = String::new();
        let mut read = 0;
        for spec in ["", "d", "03d", "+", "+04", " 03d", "x", "04x", "+03X", "b", "05b", "o", "01d"]
        {
            let format = int(spec);
            assert!(format.plain, "{spec:?}");
            for text in &texts {
                let plain = format.read_plain(text);
                read += usize::from(plain != Readings::None);
                assert_eq!(plain, format.read_padded(text, &mut scratch), "{spec:?} {text:?}");
            }
        }
        assert!(read > 5_000, "{read}");
    }

    #[test]
    fn integers_read_back_at_the_ends_of_64_bits() {
        let mut scratch = String::new();
        for spec in ["d", "+d", "030d", "x", "#X", "b", "o", ",", "_x", "*<70d", "~^66,"] {
            let format = int(spec);
            for value in [i64::MIN, i64::MIN + 1, -1, 0, 1, i64::MAX - 1, i64::MAX] {
                let text = rendered(spec, value);
                assert_eq!(format.read(&text, &mut scratch), Readings::One(value), "{spec:?}");
            }
        }
        for (spec, text) in [
            ("d", "9223372036854775808"),
            ("d", "-9223372036854775809"),
            ("d", "99999999999999999999999999"),
            ("x", "8000000000000000"),
            ("x", "10000000000000000"),
            ("+,", "+9,223,372,036,854,775,808"),
        ] {
            assert_eq!(int(spec).read(text, &mut scratch), Readings::TooLarge, "{text}");
        }
    }

    #[test]
    fn a_text_reads_as_each_value_it_could_be() {
        let mut scratch = String::new();
        let Ok(Format::Str(f)) = Format::parse(false, None, "x<3") else { panic!() };
        assert_eq!(f.read("1xx", &mut scratch), Readings::Many(vec!["1xx", "1x", "1"]));
        assert_eq!(f.read("abcd", &mut scratch), Readings::One("abcd"));
        assert_eq!(f.read("ab", &mut scratch), Readings::None);
        assert_eq!(int("0<3").read("100", &mut scratch), Readings::Many(vec![100, 10, 1]));
    }

    #[test]
    fn specs_that_are_not_reproduced_are_refused() {
        for spec in ["c", "n", "f", ".2", "zd", ",x", "1000000d", "q", "05dd", "<<<", ".", "٣d"] {
            assert!(Format::parse(true, None, spec).is_err(), "{spec:?}");
        }
        for spec in ["=5", "+", "#", ",", "d", " "] {
            assert!(Format::parse(false, None, spec).is_err(), "{spec:?}");
        }
        for conversion in ["r", "a"] {
            assert!(Format::parse(false, Some(conversion), "").is_err());
        }
    }
}
