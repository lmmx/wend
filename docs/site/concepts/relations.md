---
description: "Define a schema and a report by where they sit relative to the data, then move the data and have them follow: how an expression remembers what it was built from."
---

# Paths that move together

A project keeps a data file, a schema beside it, and a report in a neighbouring directory:

```text
project/
  data/
    trips.csv
    schema.json
  reports/
    trips.md
```

For a test, you want the data to come from somewhere else, and the schema and report should go with it. If
the code builds all three from `project/`, you change three lines and hope that is all of them. What you mean is
that the schema is *beside the data*, wherever the data is. You can say that:

```python
from wend import P, Param, T

root, name = Param("root"), Param("name")

data = P(root) / "data" / T(t"{name}.csv")
schema = data.sibling("schema.json")
report = data.cousin("../reports", T(t"{name}.md"))
```

```pycon
>>> schema
PathExpr('{root}/data/schema.json')
>>> report
PathExpr('{root}/reports/{name}.md')
```

[`sibling`][wend.PathExpr.sibling] names something in the same directory. [`cousin`][wend.PathExpr.cousin]
takes a relative route from that directory first, here up one and into `reports`, and then a name.

## Move one, and the others follow

Put the data in an archive:

```pycon
>>> moved = data.rebase(P(root) / "data", P("/archive") / "2026")
>>> moved
PathExpr('/archive/2026/{name}.csv')
```

The schema was defined from `data`. [`rebase`][wend.PathExpr.rebase] makes it again, from `moved` this time:

```pycon
>>> schema.rebase(data, moved)
PathExpr('/archive/2026/schema.json')
>>> report.rebase(data, moved)
PathExpr('/archive/reports/{name}.md')
```

The schema is beside the data, and the report is one directory up and across, as they were before. You never
wrote either of these paths.

## How it knows {#derivations}

`{root}/data/schema.json` could have been written directly. The text of the path would be the same, and
nothing would connect it with `data`. So the connection has to be stored somewhere other than the path.

Each expression remembers the operation that made it and what that operation was given. This is its
**derivation**. It is a note about history, and has no effect on the path. Two expressions with different
histories are still equal if they describe the same paths:

```pycon
>>> by_hand = P(root) / "data" / "schema.json"
>>> schema == by_hand
True
>>> schema.derived_from(data), by_hand.derived_from(data)
(True, False)
```

`schema.rebase(data, moved)` replays that history with `moved` in place of `data`. It gives what you would have
got by building the schema from `moved` to begin with. When the path you name isn't in the history, `rebase`
falls back on the text: it must be the beginning of the expression, and is swapped for the new one. That is how
`data` itself moved above, and this does the same for the root:

```pycon
>>> report.rebase(root, P("/srv"))
PathExpr('/srv/reports/{name}.md')
```

## The base is whatever was on the left {#base-and-relative-part}

The commonest piece of history is a join. An expression made by `x / y` remembers `x` as its
[`base`][wend.PathExpr.base] and `y` as its [`base_rel`][wend.PathExpr.base_rel]:

```pycon
>>> config = P(root) / "config.yaml"
>>> config.base, config.base_rel
(PathExpr('{root}'), PathExpr('config.yaml'))
>>> data.base
PathExpr('{root}/data')
```

With one argument, `rebase` replaces just that:

```pycon
>>> config.rebase(P("/etc/app"))
PathExpr('/etc/app/config.yaml')
```

## One piece, placed in several homes {#one-fragment-many-bases}

Sometimes the common part is at the *end*. Every user's cache has the same shape, below a different home
directory. Write the shared piece as a relative path, and place it [`under`][wend.PathExpr.under] each:

```pycon
>>> cache = P("cache") / "models"
>>> [cache.under(home) for home in ("/home/a/.app", "/home/b/.app")]
[PathExpr('/home/a/.app/cache/models'), PathExpr('/home/b/.app/cache/models')]
>>> cache.under(root).base
PathExpr('{root}')
```

`y.under(x)` and [`x.child(y)`][wend.PathExpr.child] are both the join `x / y`, for when it reads better that
way round.

## What this leaves open

This completes the account of what can be done with descriptions alone. Everything up to here would give the
same answers on a machine with an empty disk. But programs read files that must exist and write files that
mustn't be overwritten. [What must be true on the disk](effects.md) is where the disk comes in.

*Reference:* [`PathExpr.sibling`][wend.PathExpr.sibling], [`PathExpr.cousin`][wend.PathExpr.cousin],
[`PathExpr.rebase`][wend.PathExpr.rebase], [`PathExpr.derived_from`][wend.PathExpr.derived_from],
[`PathExpr.base`][wend.PathExpr.base], [`PathExpr.under`][wend.PathExpr.under],
[`PathExpr.child`][wend.PathExpr.child], and [SEMANTICS.md
§9](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#9-connectivity). To print an expression's
history, see [Know what a file was made from](../guides/lineage.md).
