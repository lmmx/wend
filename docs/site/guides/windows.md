---
description: "Make expressions that follow Windows path rules on any host, check values by those rules, match and find paths, and know what is not supported."
---

# Windows paths

An expression follows POSIX rules unless it is made with `flavour="windows"`. The
flavour belongs to the expression, so it gives the same strings on every host:

```python
from wend import P, Param, T

root, name = Param("root"), Param("name")
n = Param("n", type=int)

chunk = T(t"{root}/raw/{name}_{n:04d}.csv", flavour="windows")
```

```pycon
>>> chunk
PathExpr('{root}\\raw\\{name}_{n:04d}.csv', flavour='windows')
>>> print(chunk.render(root="C:/data", name="a", n=7))
C:\data\raw\a_0007.csv
>>> print(chunk.with_suffix(".parquet").render(root="//server/share", name="a", n=7))
\\server\share\raw\a_0007.parquet
```

`/` and `\` both separate names. A string, parameter or t-string joined onto an
expression takes its flavour. Two expressions of different flavours do not join:

```pycon
>>> P("C:/data", flavour="windows") / "raw"
PathExpr('C:\\data\\raw', flavour='windows')
>>> P("C:/data", flavour="windows") / P("raw")
Traceback (most recent call last):
  ...
wend.errors.FlavourError: ...
```

The flavour is never taken from the host or guessed from the text. `P("C:/data")` is a
POSIX path of two names, on Windows too.

## Values that Windows would read as something else

A value is checked by Windows rules, since `..\x`, `C:x` and `f:s` each lead somewhere
other than a file of that name:

```pycon
>>> chunk.parent.joinpath(name).render(root="C:/data", name=r"..\x")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: ...
>>> chunk.parent.joinpath(name).render(root="C:/data", name="nul")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: ...
```

So below a literal base, no value of a segment or [`SubPath`][wend.SubPath] parameter
leads outside it. **A POSIX expression does not check this.** Resolved on Windows, its
parameters accept `..\x`, so use `flavour="windows"` for untrusted values there.

## Matching and finding

Matching compares as `PureWindowsPath` does, without regard to case. Text is read as the
path spells it, and other values are read in any case:

```pycon
>>> chunk.match(r"c:\Data\RAW\Ab_0007.CSV").bindings
{'root': 'c:\\Data', 'name': 'Ab', 'n': 7}
```

[`glob`][wend.PathExpr.glob] reads the local disk of a Windows host. There the
directory decides about case: a path is found when Windows opens it as the bindings
render it. On another host, `glob` and `resolve` raise
[`FlavourError`][wend.FlavourError].

## What is not supported

Conditions and `check`, `Step`, unions and queries, schemas, `Lens`, `relate`,
`EffectGraph` and Polars know only POSIX rules, and raise `FlavourError` for a Windows
expression. `infer` returns POSIX expressions.

The check of a name covers what Windows rewrites or reserves. It does not cover the
length of a path, short names (`PROGRA~1`), Unicode normalisation, or a name that two
values give in different cases.

- [SEMANTICS.md §16](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#16-path-flavours)
  gives the rules.
