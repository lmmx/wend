# One path schema for a partitioned dataset

New York's taxi commission (TLC) publishes one Parquet file of trips per month. This
tutorial splits those files into a dataset partitioned by pickup month, and declares
where everything lives **once**. That one declaration then writes the files, finds them
again, moves them, checks the tree, and works out which steps must wait for which.

It needs Python 3.14, `wend` 0.6.0 and Polars.

```sh
uv run python pipeline.py            # the full run, on 4 MB of real TLC files
uv run --group test pytest           # the claims below, on synthetic files
```

## The catch in the data

A monthly file also holds a few trips picked up in other months. February 2024's green
file has six trips from January, and March's has two from 2008. So the month a file was
*published for* and the month a trip was *picked up in* are different facts, and the
schema gives them different names.

## 1. Declare the layout

`lake.py` holds the only path patterns of the dataset. Shortened:

```python
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
year, month = Param("year", type=int), Param("month", **MONTH)   # MONTH: int, 1 to 12

class Lake(Tree):
    month_dir = Dir(P("trips") / T(t"service={service}") / T(t"year={year:04d}")
                    / T(t"month={month:02d}"), many=True)
    trips = File(month_dir / T(t"from-{file_year:04d}-{file_month:02d}.parquet"), many=True)
    # ... and raw, monthly

lake = Lake(Param("lake"))           # no root chosen yet
```

## 2. Write and read back

The same expression makes a path and recovers its typed values.

```pycon
>>> from lake import *
>>> jan = dict(service="green", year=2024, month=1, file_year=2024, file_month=2)
>>> path = lake.trips.render(jan, lake="/lake")
>>> path
'/lake/trips/service=green/year=2024/month=01/from-2024-02.parquet'
>>> found = lake.trips.match(path)
>>> found["month"], found["file_month"]
(1, 2)
```

A path that would not be written back identically does not match, and a value outside the
declaration does not render:

```pycon
>>> print(lake.trips.match(path.replace("month=01", "month=1")))
None
>>> lake.trips.render(jan, lake="/lake", month=13)
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: ...
```

`Lake("/data").trips.glob()` does the same for every file on disk. Filtering its matches
where `(year, month) != (file_year, file_month)` lists the trips that spilled over.

## 3. Say what each step does

`partition` reads one raw file and writes one file per pickup month it finds. Only the data
knows which months, so its declaration leaves `year` and `month` unbound.

```python
partition = Step(src=lake.raw.requires(File, Exists, Readable),
                 out=lake.trips.ensures(File, Exists))
compact = Step(src=lake.month_dir.requires(Listable),
               out=lake.monthly.ensures(File, Exists))
purge = Step(old=lake.raw.ensures(Absent))
```

## 4. Ask what could go wrong, before running

`Step.bind` fixes one run's own month and leaves the rest open:

```pycon
>>> compact.bind(lake="/lake", service="green", year=2024, month=1)
Step(src='/lake/trips/service=green/year=2024/month=01', out='/lake/monthly/green/2024-01.parquet')
```

`plan` (in `lake.py`) does that for every run and hands them all to `EffectGraph`.

```pycon
>>> months = [(2024, 1), (2024, 2), (2024, 3)]
>>> graph = plan("/lake", ["green"], months)
>>> sorted(graph.dependencies()["compact green 2024-01"])
['partition green 2024-01', 'partition green 2024-02', 'partition green 2024-03']
>>> graph.conflicts
[]
```

January's compaction has to wait for **February's and March's** files. A loop that does each month in
turn is wrong. So is a fixed file name per month directory, because two runs may write it:

```pycon
>>> naive = plan("/lake", ["green"], months, partition=partition_naive)
>>> len(naive.conflicts)
3
>>> naive.conflicts[0]
<partition green 2024-01.out x partition green 2024-02.out: sometimes>
```

`relate_runs` asks the same about *any* two different source files, without listing months:

```pycon
>>> from wend import Differ, Same, relate_runs
>>> two_files = Same("lake", "service"), Differ("file_year", "file_month")
>>> relate_runs(partition.paths["out"], partition.paths["out"], *two_files).same
'never'
>>> relate_runs(partition_naive.paths["out"], partition_naive.paths["out"], *two_files).same
'sometimes'
```

Running all three on the real files shows what each mistake costs. None of them raises
an error:

| rows in the monthly file | 2024-01 | 2024-02 | 2024-03 |
|---|---:|---:|---:|
| in the planned order | 56,555 | 53,578 | 57,447 |
| month by month | 56,549 | 53,571 | 57,447 |
| one file name per month | 6 | 7 | 57,447 |

## 5. Adopt, move and validate

- **Adopt.** Polars wrote the same data with its own spelling, `month=1`. A `Lens` from that
  pattern to `monthly` maps each file to `2024-01.parquet`. The row counts agree
  with ours, which checks the pipeline independently.
- **Move.** `old.rebase(root, new)` is the same layout under another root. A `Lens`
  between the two gives each file's new path, and maps it back.
- **Validate.** `Lake(new).validate()` reports every difference at once:

```text
Report('v2': 2 extra, 1 missing)
  <missing 'v2/trips/service=green/year=2024/month=04/from-{file_year:04d}-{file_month:02d}.parquet' [trips]>
  <extra 'v2/trips/service=green/year=2024/month=1'>
  <extra 'v2/trips/service=green/year=2024/month=01/from-2024-01.parquet.tmp' [month_dir]>
```

## What this does not tell you

- **wend believes the declaration.** Had `partition` claimed that a file holds only its own
  month, the graph would have called the month-by-month loop safe.
- **The plan covers the runs you give it.** March's total is still short of the trips
  in April's file.
- **Paths are compared as text.** A symlink can make two names one file.
- **`validate` looks at names, not contents,** and only at the moment it runs.
