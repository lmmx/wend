# 2026-12-24: Choices that read back (#95)

#89 found that `choices=` and `type=` accept values that render paths nothing reads back,
and the owner decided what to do about each case. #96 and #94 did the parts that refuse
nothing. This entry is the rest: values that render unlike what they stand for, and equal
choices of different types. Both would refuse something accepted today, so both start as a
warning.

Labels: **[Decision]**, **[Definition]**, **[Fact]**, **[Measured]**, **[Limit]**.

## 1. What was decided, and what this adds

**[Decision]** (owner, #89 and #95)
- faithfulness is checked per field;
- a custom `__format__` is fine when it renders as its choice;
- an incompatible value is warned about during a transition, and refusing it is
  considered after;
- `render` never outputs the choice instead;
- distinct choices that render alike stay legal and ambiguous.

**[Definition]** SEMANTICS §3.3 states it as one rule. An accepted value *stands for* the
choice it equals, or for the plain `int`, `float` or `str` it holds where the declared
type is one of those. It is *covered* in a field if it renders there what that renders.
`WendWarning`, a `FutureWarning` so that it shows by default, reports a value that is not.

**[Definition]** Two points the decisions left open:
- *Types beside choices.* `type=int | bool` accepts `True` as itself, since `bool` is
  declared. Where another declared type also accepts the value (`type=(int, Integral)`),
  the declaration does not say which was meant, and nothing is reported.
- *A choice that does not render in the field at all.* `choices={1.0}` in `{c:d}` accepts
  `1`, renders `1` and reads it back, though `1.0` cannot be formatted there. The value
  does not render as its choice does, so it warns, and the message says why.

## 2. Where it is reported

**[Fact]** The check is made where a value becomes text, in five places of the
interpreter and `bind` (a field, a segment, a head, a `SubPath`, a nested spec).
- *Compiled renderers* only test, and leave a value that differs to the interpreter, as
  they do every error. So the message is the same by construction.
- *`bind` before a spec is known.* `t"{n!r:>{w}}"` bound with `n=True` holds a constant
  until `w` is bound. The constant now keeps the parameter it was given to, or this order
  of binding would have escaped the check.
- *Polars.* Only a Boolean column for a parameter declared `int` can differ, since every
  other mix of types is refused by the lowering. Its two values are compared once, and
  reported if a row holds one.
- *`match` and `glob`* report the readings they return (`{c!r}` reads `1.0` for
  `choices={1}`), and never the candidates they reject. *`relate` and `EffectGraph`* bind
  values of their own making, and report nothing.

## 3. The check of the check

**[Fact]** `tests/alike_test.py` holds an oracle written from §3.3 and Python's `format`.
It imports nothing of wend's. Over 24 declarations, 37 values, 14 fields and 13 routes, it
decides the path, whether a warning is due, and what must read back, with and without the
matcher's fast path.

**[Fact]** It found a bug that #94's tests missed. `choices=[Decimal("1.0")]` in `{c:+}`
rendered `+1.0` and read nothing. The search cut a field's text at the first character
that no integer has, since `+` implies `int`. #94's forms had no such spec.

## 4. What it touches

**[Measured]** On the 2026-10-21 audit's corpus (678 cases, 510 accepted), 229
bindings now warn, the number that audit counted. Of the other 281, 280 read back. The last is `nan`
under `!r`, a limit of §7.

**[Measured]** On 56,551 New York green taxi trips (January 2024), five coded columns
bound to `choices` of their documented codes, nulls left out:

| rows from | bindings | warn | of those, read back | silent, not read back |
|---|---:|---:|---:|---:|
| Polars `iter_rows` | 269,092 | 0 | | 0 |
| PyArrow `to_pylist` | 269,092 | 0 | | 0 |
| pandas, `dtype_backend="pyarrow"` | 269,092 | 0 | | 0 |
| pandas `to_dict("records")` | 269,092 | 159,405 (59%) | 0 | 0 |
| pandas `iterrows`, number columns | 215,956 | 215,956 (all) | 0 | 0 |

pandas reads an integer column with missing values as `float64`, so three of the five
columns render `trips/1.0`. `iterrows` makes every number of a row a float. With
`type=int`, or in `{c:02d}`, the same values were refused already. So the warning falls on
untyped `choices` alone, and there on paths that no `match` ever found.

**[Measured]** Cost, best of 15 on one machine, in ns per call:

| parameter | `render` before, now | compiled before, now |
|---|---|---|
| `type=int` | 2,159, 2,334 | 337, 341 |
| `str` choices | 2,929, 3,165 | 499, 584 |
| `StrEnum` choices | 1,993, 3,507 | 295, 442 |
| `float` choices | 2,266, 3,677 | 396, 590 |
| `True` for `type=int` (warns) | 2,024, 7,701 | 223, 10,679 |

Timings on this machine vary by up to half between runs. A value of the one type that all
the choices have (`str`, `int` or `bool`) is settled by a type test. Others are looked up.
A value that warns goes through the interpreter and `warnings`.

## 5. The way to refusing

1. This release: warn, with no path changed. MIGRATING.md gives the usual causes and fixes.
2. `warnings.filterwarnings("error", category=wend.WendWarning)` holds a program to the
   later rule now, on every route that renders or binds (tested). It is stricter than the
   later rule for `match` and `glob`, which raise at a reading that will be left out.
3. A later release raises `InvalidBindingError` where this one warns, and refuses the
   declaration. `match` then drops the readings it warns of now.

After step 3 a field with `choices` renders exactly the choices' texts, so `relate` could
read `choices` as exhaustive without `builtin_values=True`, which today it may not.

## 6. Limits

- **[Limit]** `{1, True}` is merged by Python before wend sees it. Only a list, tuple or
  other sequence can be reported.
- **[Limit]** A type that is not `int`, `float`, `bool` or `str` promises nothing about
  its subclasses: a `datetime` for `type=date` is not reported.
- **[Limit]** Each distinct value gives its own message, so a column of NumPy floats in an
  `{x!r}` field prints one line for each.

The measurements are `docs/journal/scripts/2026-12-24-choices-transition.py`.

## 7. Types that name their values

**[Fact]** Two declared types rendered and never read back, found again by the typed-bindings
work: an `Enum` class whose `T(text)` fails (`Colour("Colour.RED")`, `One("1")`), and
`type=Path` at a head, which was read as `str` alone and then refused by its own type.

**[Definition]** An `Enum` class is a finite declaration, as `choices` are, so its members
are read by their texts in the same way. A head or `SubPath` whose type takes no plain
`str` is read as `T(text)`, as a field is.

**[Definition]** Where a type beside the `Enum` reads the text, that reading stands alone:
`type=int | One` reads `1` as the int and `type=str | One` as the str, or paths that match
today would become ambiguous. The cost is that `One.ONE` does not read back under those
unions, unless `choices` name it.

**[Fact]** So both only add readings, and `match` can newly raise only where two `Enum`
members render alike: under a spec, or as equal members of two classes (`type=I | J`).
Members are kept in a tuple. A set lost one of two equal members, which is the collapse
of §1 again, and raised `TypeError` for an `Enum` whose members are unhashable. The review
found all three.

**[Limit]** A type whose constructor refuses its own text, such as `datetime.date`, is still
not read. `choices` read its values.

**[Limit]** These readings come from the full search, not the one-parse plan. The
typed-bindings work measured `match` on `{root}/{split}/{idx:05d}.parquet` at about 3 µs
with `root` untyped and 30 µs with `type=Path`. A plan could convert a head's text once.
