# A partitioned taxi dataset

The project behind the [tutorial](https://lmmx.github.io/wend/tutorial/taxi-dataset/): New
York's monthly taxi files, split into a dataset partitioned by pickup month. It runs on
wend 0.6.1 from PyPI, not on this repository's source.

```sh
cd examples/taxi
uv run python pipeline.py    # downloads 4 MB of TLC's files into data/, checked by digest
uv run --group test pytest   # the same claims on small synthetic files
```

`output.txt` is what `pipeline.py` prints, with the temporary directory written as `WORK`.

- `lake.py`: the layout, what each step declares, and the plan of every run.
- `pipeline.py`: plans, writes, discovers, adopts a tree Polars wrote, copies it to another root and validates.
- `jobs.py`: the data work, in ordinary Polars.
- `baseline.py`: the same layout in pathlib, f-strings and regexes.

A trip's pickup month (`year`, `month`) and the month its file was published for
(`file_year`, `file_month`) are different parameters, since a file holds some trips of other
months. The step that splits a file leaves the first two unbound: only the data knows them.
