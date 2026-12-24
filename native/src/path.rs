//! Canonical POSIX paths: `str(PurePosixPath(s))`, and its split into segments.

pub struct Split<'t> {
    pub path: &'t str,
    /// The length of the path's anchor: "", "/" or "//".
    pub anchor: usize,
    pub nul: bool,
}

const LOW: u64 = 0x7f7f_7f7f_7f7f_7f7f;

/// The high bit of each byte of `word` that is zero.
fn zeros(word: u64) -> u64 {
    !(((word & LOW) + LOW) | word | LOW)
}

/// Finds the segments of `path` in `out`, as byte ranges, or returns `None` if pathlib
/// would write the path otherwise.
///
/// Paths are short and separators frequent, so this looks at eight bytes at a time
/// rather than searching for each separator.
fn split<'t>(path: &'t str, out: &mut Vec<(usize, usize)>) -> Option<Split<'t>> {
    out.clear();
    let bytes = path.as_bytes();
    let anchor = anchor(bytes);
    let mut start = anchor;
    let mut nul = 0;
    let mut segment = |end: usize| {
        let name = &bytes[start..end];
        out.push((start, end));
        start = end + 1;
        !matches!(name, b"" | b".")
    };
    if path == "." || (anchor > 0 && bytes.len() == anchor) {
        return Some(Split { path, anchor, nul: false });
    }
    let rest = &bytes[anchor..];
    let chunks = rest.chunks_exact(8);
    let tail = chunks.remainder();
    let mut last = [b'.'; 8];
    last[..tail.len()].copy_from_slice(tail);
    let words = chunks.map(|c| c.try_into().expect("eight bytes")).chain([last]);
    for (i, word) in words.map(u64::from_le_bytes).enumerate() {
        nul |= zeros(word);
        let mut slashes = zeros(word ^ (0x0101_0101_0101_0101 * u64::from(b'/')));
        while slashes != 0 {
            if !segment(anchor + i * 8 + slashes.trailing_zeros() as usize / 8) {
                return None;
            }
            slashes &= slashes - 1;
        }
    }
    segment(bytes.len()).then_some(Split { path, anchor, nul: nul != 0 })
}

/// pathlib keeps exactly two leading slashes, and reads three or more as one.
fn anchor(bytes: &[u8]) -> usize {
    match bytes {
        [b'/', b'/', b'/', ..] => 1,
        [b'/', b'/', ..] => 2,
        [b'/', ..] => 1,
        _ => 0,
    }
}

/// `path` in canonical form (built in `scratch` if it is not already), and its segments
/// in `segments`.
pub fn canonical<'t>(
    path: &'t str,
    scratch: &'t mut String,
    segments: &mut Vec<(usize, usize)>,
) -> Split<'t> {
    if let Some(split) = split(path, segments) {
        return split;
    }
    let at = anchor(path.as_bytes());
    scratch.clear();
    scratch.push_str(&path[..at]);
    for name in path.split('/').filter(|n| !matches!(*n, "" | ".")) {
        if scratch.len() > at {
            scratch.push('/');
        }
        scratch.push_str(name);
    }
    if scratch.is_empty() {
        scratch.push('.');
    }
    split(scratch, segments).expect("a rebuilt path is canonical")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What `canonical` must give, written the slow way.
    fn expected(path: &str) -> (String, Vec<&str>) {
        let slashes = path.len() - path.trim_start_matches('/').len();
        let anchor = ["", "/", "//"].get(slashes).copied().unwrap_or("/");
        let names: Vec<_> = path.split('/').filter(|n| !n.is_empty() && *n != ".").collect();
        let whole = format!("{anchor}{}", names.join("/"));
        (if whole.is_empty() { ".".to_owned() } else { whole }, names)
    }

    fn check(path: &str) {
        let (mut scratch, mut segments) = (String::new(), Vec::new());
        let split = canonical(path, &mut scratch, &mut segments);
        let (whole, names) = expected(path);
        let (text, nul) = (split.path.to_owned(), split.nul);
        assert_eq!(text, whole, "{path:?}");
        assert_eq!(nul, path.contains('\0'), "{path:?}");
        let got: Vec<_> = segments.iter().map(|&(a, b)| &text[a..b]).collect();
        assert_eq!(got, names, "{path:?}");
    }

    #[test]
    fn short_paths_are_canonical_as_pathlib_writes_them() {
        let mut paths = vec![String::new()];
        let mut from = 0;
        for _ in 0..7 {
            let until = paths.len();
            for i in from..until {
                paths.extend(['/', '.', 'a', '\0'].map(|c| format!("{}{c}", paths[i])));
            }
            from = until;
        }
        paths.iter().for_each(|p| check(p));
    }

    /// Paths are read eight bytes at a time: each byte at each place in a longer path,
    /// among them those that differ from "/" and NUL in one bit.
    #[test]
    fn every_byte_is_found_where_it_is() {
        for lead in 0..18 {
            for c in ['/', '\0', '\u{1}', '.', '\u{80}', '\u{2f00}', 'o', '\u{7f}'] {
                for tail in ["", "b", "/", "/c", "é/bcdefgh/i"] {
                    check(&format!("{}{c}{tail}", "a".repeat(lead)));
                    check(&format!("//{}{c}{tail}", "/a".repeat(lead)));
                }
            }
        }
    }
}
