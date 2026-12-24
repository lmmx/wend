# 2026-12-24: Typed bindings: what a class can say that a t-string cannot

*Continued by [Records with less to declare and less to run](2026-12-24-record-layouts.md): the
parameters need no `Param` of their own, and the times of §5 are superseded.*

`PathExpr[C, K, Q]` types what a path declares. It says nothing about which parameters the
path has or what they hold, so `render(idx="7")`, `render(indx=7)` and `m["indx"]` pass both
checkers, and `match` gives `Any`. This entry asks how much of that can be typed without a
checker plugin, on Pyright 1.1.414 and ty 1.5.0.

Labels: **[Fact]**, **[Measured]**, **[Refuted]**, **[Interpretation]**, **[Proposal]**.

## 1. The answer

**[Refuted]** The parameters of a t-string cannot be inferred. To both checkers its type is
`Template`, with nothing of its contents.

**[Proposal]** A class can declare them. `Records(Shard, expr)` relates a class to an
expression. The class's constructor types the bindings, its instances are what `match`
returns, and that the two agree is checked at run time, once, where they are related:

```python
@dataclass(frozen=True)
class Shard:
    root: Path
    split: Literal["train", "val"]
    idx: int


root, split, idx = Param("root"), Param("split"), Param("idx")
raw = (P(root) / split / T(t"{idx:05d}.parquet")).requires(File, Exists, Readable)
shards = Records(Shard, raw)

shards.render(root=Path("/d"), split="trian", idx=7)  # error: not a member
shards.render(root=Path("/d"), split="train")  # error: idx is missing
shard = shards.match("/d/train/00007.parquet")  # Shard | None
shards.expr.checked(shard)  # still Checked[file, exists, read]
```

It is `wend._experimental.records`, not shipped. No core module changes.

## 2. What a t-string tells a checker

**[Measured]** `experiments/typed_bindings/tstrings.py`, the same in both:

| of `t"part_{idx:05d}.parquet"` | type | lost |
|---|---|---|
| the string | `Template` | not generic |
| `.strings` | `tuple[str, ...]` | the literal text |
| `.interpolations` | `tuple[Interpolation[Any], ...]` | how many |
| `[0].value` | `Any` | that it is a `Param`, and which |
| `[0].expression`, `.format_spec` | `str` | the name `idx`, the spec `05d` |

**[Fact]** PEP 750 defines `Template` with no type parameters. No annotation in wend can
recover what the expression's type has already dropped. PEP 827 (a draft for 3.16) would let a
class be computed from others, and does not mention templates.

**[Measured]** Two things are still checked. Each interpolated expression is checked before it
is forgotten: `t"{indx:05d}"` is an undefined name, so parameters held in variables are guarded
against misspelling inside the template. The spec is not: `t"{'a':05d}"` passes.

`Param("idx")` is not enough by itself either: `{idx}` reads a `str` and `{idx:05d}` an `int`,
so the type of an untyped parameter's value is decided by a spec that no checker shows.

## 3. The alternatives

All in `experiments/typed_bindings/`, each with its errors marked and checked in both.

| form | missing name | unknown name | wrong type | recovered value | in a t-string |
|---|---|---|---|---|---|
| generic `Param[int]`, `m[idx]` (`param_types.py`) | no | no | no | one at a time | names not known |
| the parameters as a union in the type (`rows.py`) | **yes** | **yes** | **yes** | **yes**, by key | listed again, and believed |
| `**kw: Unpack[X]` for a class generic in `X` (`keywords.py`) | | | | | not expressible |
| a class of descriptors (`fields.py`) | **yes** | **yes** | **yes** | **yes** | checked at run time |
| **an ordinary class, by its constructor** (`uses.py`) | **yes** | **yes** | **yes** | **yes** | checked at run time |

- **Generic `Param`** types each `m[idx]` and no whole. `type=int | None` has no type to
  give, since `type[X]` takes only a class.
- **The union** is the most interesting loser. It is `C`'s encoding again: `/` adds
  `Is["idx", int]` to a union, and bindings are contravariant, so "binds at least these" is
  subtyping, in any order. An earlier form that solved for the arguments one by one failed in
  Pyright, which matches a union's members in order. It stops at the t-string, where the
  parameters must be listed again and a wrong list is *believed*. It stops at `parent` and
  `bind`, which would have to remove members from a union. And it needs a fourth
  parameter on `PathExpr`, beside the three being settled now.
- **`Unpack[X]`** needs a concrete `TypedDict`. A `TypedDict` cannot be used through its
  constructor either: that is overloaded, and Pyright rejects it.
- **Descriptors** type as well as the ordinary class and save one line per parameter, for a
  base class of wend's own. Dataclasses, NamedTuples, attrs classes and Pydantic models could
  not be used.
- **The constructor** works because a class passed as `Callable[S, B]` gives both its signature
  and its instance type, which both checkers infer:
  `Records[(root: Path, split: Literal['train', 'val'], idx: int), Shard, PathExpr[...]]`.

## 4. Who establishes what

**[Interpretation]** A checker cannot see that `Shard` describes `raw`. Writing it as a type
and casting would be a claim nobody had checked. So:

| claim | by | when |
|---|---|---|
| a call names every field, no other, at its type | the checker, from the constructor | always |
| `m.idx` is an `int` | the checker, from the class | always |
| the fields are the parameters, and no `Param` contradicts one | `Records`, raising `RecordError` | once, at import for a module |
| every value given or read is of its field's type | `Records` | each call |
| the instance renders to the path it was matched from | `Records` | each match |

`match` builds the instance by *calling* the class with the values read, so it is one. A class
that raises `ValueError` refuses a reading; one that changes a value must still stand for the path.

A field may only have a type whose values can be recognised by looking at them: a class, a
`Literal`, or a union of those. `NewType`, `list[int]` and a `Protocol` are refused, since
`match` could not show that a value is one. So is a field with no
annotation: for `i = attr.ib(type=int)` both checkers show an `int`, and the first version of
this read it as `Any` and gave a `str`, which review found. The other annotations are *used*: an untyped
`{idx}` reads an `int` when the field says `int`.

The dynamic API is untouched. `shards.expr` is a `PathExpr` with its three effect parameters as
they were, `E` in `Records[S, B, E]`. Everything that takes a mapping already takes an instance.

`check_fields(Job, step)` is the same comparison for a `Step`. `step.check(Job(...))` and
`step.bind(Job(...))` are then calls whose names and types were checked at `Job(...)`.

With Pydantic, `shard: Annotated[Shard, shards]` is a field whose static type is `Shard`, given
as a path, an instance or bindings. That the annotation and its metadata agree is checked when
the model is defined. `PathOf` can only give a `Match`.

## 5. Measured

`soundness.py` generates classes (dataclass, NamedTuple, attrs), expressions with the same
parameters, and calls, right and wrong. It runs them and compares both checkers with what
happened. A value is judged against the *revealed* type by the harness's own rule.

**[Measured]** 450 layouts (150 each at seeds 0, 1 and 2), the same counts in both checkers:

| | |
|---|---|
| recovered values not of their revealed type | **0** of 8,387, from 3,282 matched paths |
| right calls rejected | **0** of 1,800 |
| calls with a missing, misspelt or extra name, accepted | **0** of 1,350 |
| wrongly typed values rejected | 2,352 of 2,629 |
| of those, rendered without an error by the dynamic API | 1,018 |
| accepted, then refused at run time: text the position cannot hold | 210 |
| accepted, then refused at run time: an `int` for a `float` | 67 |
| classes contradicting a `Param`, accepted | **0** of 921 |

The two accepted kinds are deliberate tests of what types do not say. Breaking a rule of
`records.py` (values not checked, instances not made by the class, declarations not compared)
is caught each time.

**[Measured]** On one expression, `render` takes 12 µs against 8, and `match` 28 µs against 4,
since the match is checked again as an instance. Code matching millions of paths should use the
expression.

**[Measured] Two gaps in the core**, found because rendered paths did not match back. Both
render and never match: `Param("root", type=Path)` at a head or as a `SubPath`, whose text is
compared with the type as a `str`, and `Param("n", type=Level)` for an `IntEnum`, since
`Level("1")` is no member (`choices=Level` reads it). `Records` reads both. The core is
unchanged here.

## 6. What it does not do

- **The class and the expression are not compared by a checker.** A mistake fails when the
  module is imported, not in the editor.
- **Some of the parameters.** `glob(root=...)` and a partial `bind` take a subset of a
  constructor's parameters, which has no type, so those keywords are checked at run time only.
  Bind first, then make `Records` of the result with a smaller class.
- **Derived paths.** `parent` and `rebase` may have other parameters. Derive first. `Records`
  declares the parameters' types by `bind`, so `shards.expr.rebase(new)`, which needs a join,
  is refused too: use the original expression.
- **Content.** `str` accepts `"a/b"` where one segment is asked, and `float` accepts `7` by the
  typing specification's promotion. Both are refused at run time.
- **Pydantic models.** ty types a model's constructor as lax, so `idx="7"` passes, as Pydantic
  itself would coerce it. Pyright rejects it.
- **Unions** (`PathUnion`) are not covered.
- **Checkers.** Only Pyright and ty, at the pinned versions.

## 7. Next

**[Proposal]** If this is wanted, `Records` becomes a public module with the names reviewed.
Nothing here needs it to be decided with the effect types: it holds an expression and adds no
parameter to one. The two core gaps of §5 are being fixed separately, on top of #95. The
tests here do not depend on either answer.
