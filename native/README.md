# wend-native

An experimental native matcher for [wend](https://github.com/lmmx/wend): many paths in,
one typed column per parameter out.

```python
from wend import P, Param, Segment, T
from wend_native import match_columns

root, split = Param("root"), Segment("split")
idx = Param("idx", type=int)
shard = root / "data" / split / T(t"chunk_{idx:04d}.parquet")

found = match_columns(shard, paths)  # a list of paths, or a column of Arrow strings
polars.DataFrame(found)  # or pyarrow.table(found): root, split, idx (Int64)
found.to_pydict()  # Python lists, with None where a path does not match
```

It is not released. wend does not depend on it, import it or need Rust, and its own
wheel stays pure Python.

## What it computes

What `shard.match(path)` gives for each path. wend's Python remains the reference:

- **A plan** holds the expression's head and segments over typed slots, with each field's
  conversion and format spec. A slot holds a value (7), and the plan knows its text
  (`0007`). Every reading renders back to its path.
- **An expression without an exact plan** is matched by wend, path by path, and
  `found.fallback` says why: `!r` and `!a`, floats and bools, locale and character
  specs, an untyped field that could read an int or a str (`{u:05}`), specs that hold
  parameters, `Under` conditions, and choices that are not plain values of one type.
- **A path the plan cannot decide** is given to wend alone, in the paths' order: one with
  several readings, an int beyond 64 bits, a file name that is not valid Unicode, or an
  `os.PathLike`. `found.referred` counts them.
- **Ambiguity** is `wend.glob`'s: `ambiguous="raise"` (the default), `"skip"`, or a
  callable that takes each error.

An int beyond 64 bits and a file name that is not valid Unicode are kept exactly in
`to_pydict()`. Exporting them to Arrow raises `OverflowError`, since no column holds them,
and exporting a fallback's rows raises `TypeError`.

`threads=` caps the threads, by default one per CPU. The GIL is held while they run.

## Building and testing

With [uv](https://docs.astral.sh/uv/) and a Rust toolchain, from the repository's root:

```sh
uv sync
uv pip install 'maturin>=1.9,<2' pyarrow
uv run --no-sync maturin develop --release -m native/Cargo.toml
uv run --no-sync pytest -c native/pyproject.toml native/tests
uv run --no-sync python bench/bench.py match_columns walk_columns
```

A later `uv sync` removes it again. The benchmark leaves its rows out where it is not
installed. The journal entry
([2026-12-24](https://github.com/lmmx/wend/blob/master/docs/journal/2026-12-24-native-37.md))
has the measurements and what they were judged against.

`cargo test` loads a shared libpython: set `PYO3_PYTHON` to a Python 3.14 and
`LD_LIBRARY_PATH` to its library directory, as `.github/workflows/native.yml` does.
