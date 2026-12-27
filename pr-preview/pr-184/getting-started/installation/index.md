# Installation

wend needs **Python 3.14 or later**. You describe a path to it with a template string, `t"..."`, and [PEP 750](<https://peps.python.org/pep-0750/>) added those in 3.14. On an earlier Python, `t"..."` is a syntax error.

```sh
pip install wend
```

or, in a project managed with uv:

```sh
uv add wend
```

To check that it works:

```pycon
>>> from wend import Param, T
>>> name = Param("name")
>>> T(t"data/{name}.csv").render(name="trips")
'data/trips.csv'
```

That is all you need for the [quickstart](<https://lmmx.github.io/wend/pr-preview/pr-184/getting-started/quickstart/index.md>), the tutorial and most of the guides.

## Extras, for using wend with another library

The core package has no dependencies. Three parts of wend work with another library, and each has an extra that installs it:

| if you want to | extra | which adds |
| --- | --- | --- |
| check the path fields of a Pydantic model against a layout | `pydantic` | `wend.pydantic.PathOf` ([guide](<https://lmmx.github.io/wend/pr-preview/pr-184/integrations/pydantic/index.md>)) |
| make a path for every row of a Polars DataFrame | `polars` | `wend.frame.resolve_frame` ([guide](<https://lmmx.github.io/wend/pr-preview/pr-184/integrations/polars/index.md>)) |
| search or infer a layout on S3, GCS or another store | `fsspec` | `wend.fs.FsspecFS` and `wend.fs.url_to_fs` |

```sh
pip install "wend[polars]"
uv add "wend[pydantic,fsspec]"
```

The `fsspec` extra installs fsspec alone. A store's own backend, such as s3fs for S3 or gcsfs for Google Cloud Storage, is installed separately.

## Next

[Quickstart](<https://lmmx.github.io/wend/pr-preview/pr-184/getting-started/quickstart/index.md>): describe one small dataset, and use the description to write, find and check its files.
