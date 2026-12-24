# 2026-12-24: Records with less to declare and less to run

`2026-12-24-typed-bindings.md` relates a class to an expression, so that both checkers type its
bindings and its matches. Two costs were left. Every parameter was written three times: a field,
a variable, and the string in `Param("idx")`. And a match took 28 µs where the dictionary it
replaces takes 3. This entry removes most of both. `Records` stays in `wend._experimental`.

Labels: **[Fact]**, **[Measured]**, **[Refuted]**, **[Interpretation]**.

## 1. A layout is a function of an instance

```python
@dataclass(frozen=True)
class Shard:
    root: Path
    split: Literal["train", "val"]
    idx: int


shards = Records(Shard, lambda s: P(s.root) / s.split / T(t"{s.idx:05d}.parquet"))
```

Each name is declared once. Nothing new has to be learnt by a checker: the second argument is a
`Callable[[B], E]`, `B` is known from the class, and so `s` is a `Shard`.

**[Measured]** In both checkers (`experiments/typed_bindings/uses.py`):
- `s.indx` is an error, inside the t-string too. This is the one part of a template that a
  checker does look at, and it is now the part that names the parameters;
- `P(s.root) / s.idx` is an error, since an `int` is no path operand (`t"{s.idx}"` is);
- the effect types survive: `lambda s: (...).requires(File, Readable)` gives
  `Records[..., Shard, PathExpr[Literal['file', 'read'], IsFile, Never]]`;
- a method serves as well: `Records(Log, Log.where)`.

A field that is several segments says so in its annotation, `Annotated[str, Kind.SUBPATH]`,
which both checkers read as `str`. An expression with its own `Param`s is accepted as before.

## 2. What is assumed, and what checks it

**[Interpretation]** `Records` finds the expression by calling the layout with parameters where
the checker was told there are values. That is only right for a layout that *places* its
fields. A layout that looks at one was traced for a value it does not have:

```python
lambda s: P(s.root) / ("a" if s.split == "train" else "b")  # a Param is not "train"
```

Untreated, that is a cast in disguise: it would trace as `{root}/b` for every split. So:

- **While tracing**, a parameter refuses to be compared with a value, hashed, tested, or turned
  into a string. `==`, `if s.idx`, `{...}.get(s.split)`, `str(s.idx)` and an f-string raise.
  Operations it never had (`s.idx > 3`, `s.split.upper()`) raise already.
- **After tracing**, the layout is called as the ordinary function it is, on sample instances,
  and must give the path the expression gives. The samples include every member of a `Literal`
  or enumeration, both `bool`s, and `None` where it is allowed. This catches the questions a
  parameter cannot refuse: `s.run is None` and `isinstance(s.idx, int)`.

Both raise `RecordError` where the `Records` is made. `tests/records_test.py` has a layout for
each of these ways.

**What is left.** A question that no sample answers differently (`s.name is SENTINEL`, or a
helper that catches the refusal) is not seen. The sample check is a test and not a proof. What
stays certain is that `render` and `match` agree with each other, since both use the one
expression. A class none of whose samples can be made (its constructor refuses them) gets the
first check only.

## 3. Where the time went

**[Measured]** `experiments/typed_bindings/bench.py`, in µs, on `{root}/{split}/{idx:05d}.parquet`:

| | render | match | before: render / match |
|---|---|---|---|
| dynamic, a dictionary | 4.2 | 2.7 | |
| a dataclass of `str`, `str`, `int` | 2.0 | 2.9 | |
| of `Path`, `Literal`, `int` | 2.7 | 7.7 | 12 / 28 |
| the same with a `StrEnum` | 2.9 | 8.0 | |
| a `NamedTuple` | 2.5 | 7.6 | |
| a Pydantic model | 3.4 | 8.5 | |

Making a `Records` takes 1 to 2 ms, once.

- **Checks** of each field are generated for the class, exact type first. `render` is faster than
  the dynamic one because it goes straight to the compiled function, as `compile()` would.
- **The second rendering** of a match was there because a class may change a value. If every
  field *is* the object that was read, nothing changed, and the reading was already rendered to
  the path.
- **[Fact]** Declaring `type=Path` at the head, which reads a `Path` since #155, takes an
  expression off the one-parse plan of SEMANTICS.md §8: 3 µs becomes 30. An enumeration
  does the same. `Records` parses such a path by an expression of the same *texts*, which has a
  plan, and makes the values itself. As that is another expression, its reading is rendered
  through the real one before it is believed, which is most of the remaining 5 µs.

Two uses of one name can write one value as two texts (`{lvl:03d}-{lvl}`), so those keep the
full search.

## 4. The same guarantees, measured again

**[Measured]** Each generated program is now written twice, with an expression and with a layout.
For 450 of them (seeds 0, 1 and 2), with equal counts in both checkers:

- 0 of 8,403 recovered values are outside their revealed type;
- 0 of 1,800 right calls are rejected, and 0 of 1,350 with a wrong name accepted;
- on all 9,260 paths tried, the expression form, the layout form and the full search give the
  same instance, the same `None` or the same ambiguity;
- each right call gives one path by `Records`, by the expression, and by calling the layout.

Three broken rules (values not checked, declarations not compared, a name used twice read as if
once) are each caught.

## 5. Other ways to declare less

- **A decorated function**, `def shard(root: Path, idx: int): return ...` (`functions.py`), is
  shorter still and types bindings as well. But what it recovers has a signature and no
  attributes: `m.idx` cannot be typed, only `m.into(f)` for an `f` of the same parameters. A
  class is one line more and gives the value its type.
- **Descriptors** (`fields.py`) remove the lambda and need a base class of wend's own.

Partial bindings (`glob(root=...)`) remain checked at run time only, as §6 of the first entry says.
