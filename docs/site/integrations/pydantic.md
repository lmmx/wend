---
description: "A job's settings name an input, an output and a config file. Have Pydantic reject a path that doesn't fit your layout, or a file that isn't there, while the settings are being read."
---

# Check the paths in a Pydantic model

A job is described by a small config: which file to read, which to write. Pydantic can tell you that both are paths. It can't tell you that
the output has the wrong name for your dataset, or which split and number that name stands for. You find that out later, from the
job.

[`PathOf`][wend.pydantic.PathOf] gives a field a layout to fit. A path that doesn't fit is a validation error like any other, reported with the
rest before the job begins.

You need Python 3.14 and the `pydantic` extra:

```sh
pip install "wend[pydantic]"
```

Run the examples in order, in an empty directory. If `Param` and `T` are new to you, the [quickstart](../getting-started/quickstart.md)
introduces them. [`Segment`][wend.Segment] is a gap for one name, here with a list of the names allowed, and
[`counter`][wend.counter] writes numbered names such as `shard_003.parquet`.

## Give each field its layout {#a-model-with-path-fields}

Start with the files the job will read:

```python
from pathlib import Path

Path("data/raw").mkdir(parents=True)
Path("data/raw/mon.csv").write_text("id,value\n1,3\n")
Path("job.toml").write_text("workers = 4\n")
```

```python
from typing import Annotated

from pydantic import BaseModel

from wend import Exists, File, Match, P, Param, Segment, T, counter
from wend.pydantic import PathOf

root, day = Param("root"), Param("day")
split = Segment("split", choices={"train", "test"})

raw = P(root) / "raw" / T(t"{day}.csv")
shard = P(root) / split / counter("shard", width=3, suffix=".parquet")


class Job(BaseModel):
    src: Annotated[Path, PathOf(raw.requires(File, Exists))]
    dst: Annotated[Match, PathOf(shard)]
    config: Annotated[Path, File, Exists]
```

- `src` has to fit the layout `raw`. Since that also requires `File` and `Exists`, it has to be there.
- `dst` has to fit `shard`. Its type is [`Match`][wend.Match], so you will get the values as well as the path.
- `config` can be called anything, and must be an existing file. Conditions work on their own.

## Give a path, and get its values {#a-path-as-input}

```pycon
>>> job = Job(src="data/raw/mon.csv", dst="data/test/shard_007.parquet", config="job.toml")
>>> job.src
PosixPath('data/raw/mon.csv')
>>> job.dst
Match('data/test/shard_007.parquet', {'root': 'data', 'split': 'test', 'idx': 7})
>>> job.dst["idx"]
7
```

`dst` arrived as text, and the split and number were read out of it. The path must have [exactly one
reading](../concepts/matching.md#ambiguity-is-an-error).

## Or give the values, and get a path {#bindings-as-input}

People would often rather write the split and number, and leave the name to the layout. The same fields accept that. Anything that isn't a path
is taken as values: a mapping, a dataclass or another model.

```pycon
>>> job = Job(
...     src={"root": "data", "day": "mon"},
...     dst={"root": "data", "split": "train", "idx": 3},
...     config="job.toml",
... )
>>> job.src
PosixPath('data/raw/mon.csv')
>>> job.dst
Match('data/train/shard_003.parquet', {'root': 'data', 'split': 'train', 'idx': 3})
```

Defaults apply here, as they do in `render`.

## What goes in the JSON {#the-fields-type}

You choose what a field holds with its type: a `Path`, a `str` or a `Match`. In JSON they are all written as the path. The schema records the
layout, for whoever has to write the config:

```pycon
>>> job.model_dump_json()
'{"src":"data/raw/mon.csv","dst":"data/train/shard_003.parquet","config":"job.toml"}'
>>> Job.model_json_schema()["properties"]["dst"]
{'format': 'path', 'title': 'Dst', 'type': 'string', 'x-wend-pattern': '{root}/{split}/shard_{idx:03d}.parquet'}
```

## Read the errors {#invalid-input}

Three things are wrong with this one, and all three are reported:

```pycon
>>> from pydantic import ValidationError
>>> try:
...     Job(src="data/raw/tue.csv", dst="data/val/shard_001.parquet", config="data")
... except ValidationError as e:
...     print(e)
3 validation errors for Job
src
  'data/raw/tue.csv' does not exist (required: Exists) [type=wend_condition, input_value='data/raw/tue.csv', input_type=str]
dst
  data/val/shard_001.parquet does not match {root}/{split}/shard_{idx:03d}.parquet [type=wend_no_match, input_value='data/val/shard_001.parquet', input_type=str]
config
  'data' is not a regular file (required: File) [type=wend_condition, input_value='data', input_type=str]
```

The `type` tells them apart: `wend_no_match` for a path that doesn't fit, `wend_ambiguous` for one that fits in more than one way,
`wend_condition` for a condition that failed, and `wend_render` for values that don't make a path:

```pycon
>>> try:
...     Job(
...         src="data/raw/mon.csv",
...         dst={"root": "data", "split": "train"},
...         config="job.toml",
...     )
... except ValidationError as e:
...     print(e.errors()[0]["type"], e.errors()[0]["msg"])
wend_render Missing bindings: ['idx']
```

A name is ambiguous when the layout doesn't say where one value ends and the next begins. In `tool-1.0.tar.gz`, the last part could be `gz` or `tar.gz`:

```pycon
>>> stem, ext = Param("stem"), Param("ext")
>>> class Package(BaseModel):
...     file: Annotated[str, PathOf(P("dist") / T(t"{stem}.{ext}"))]
>>> try:
...     Package(file="dist/tool-1.0.tar.gz")
... except ValidationError as e:
...     print(e.errors()[0]["type"])
wend_ambiguous
```

Checking `Exists` reads the disk. So creating such a model can fail on one machine and work on another, and it tells you
about [the moment it was created](../concepts/effects.md#checks-are-point-in-time).

## Keep a path inside a directory {#conditions-as-validators}

Fitting a layout is not the same as being in the right place. `raw` begins with an open `root`, so `../../etc/raw/x.csv` fits it. If the config
comes from someone you don't trust, also say where the path must be. [`Under`][wend.Under] does that, and works on its own when its base is fixed:

```pycon
>>> from wend import Under
>>> class Export(BaseModel):
...     out: Annotated[Path, Under(P("/data/exports"))]
>>> Export(out="/data/exports/2026-10")
Export(out=PosixPath('/data/exports/2026-10'))
```

If the base has a gap in it, such as `root`, a bare field has no value to put there. `PathOf` has, because it reads `root` from the path it is given. So
declare `Under` on the expression and use that:

```pycon
>>> class Upload(BaseModel):
...     path: Annotated[Path, PathOf(raw.bind(root="data").requires(Under("data")))]
>>> Upload(path="data/raw/mon.csv")
Upload(path=PosixPath('data/raw/mon.csv'))
```

Put it on the field alone, and you are told when the class is defined:

```pycon
>>> class Upload(BaseModel):
...     path: Annotated[Path, Under(P(root))]
Traceback (most recent call last):
  ...
TypeError: Under('{root}') needs bindings for ['root']: declare it on an expression and annotate the field with PathOf(expr)
```

## Where this leads

- [Configure an application's paths](../guides/settings.md) goes the other way, and fills in paths *from* a model.
- API reference: [`wend.pydantic`][wend.pydantic], [`PathOf`][wend.pydantic.PathOf], [`Match`][wend.Match],
  [`wend.bindings`][wend.bindings].
