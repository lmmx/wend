# The rules of data-dependent steps

What `wend._experimental.data_steps` decides, over finite sets: no path pattern, no
filesystem and no wend. It is written so that a model made by someone else, as in Lean, can be
held against it in two ways: prove T1 to T7 from R1 to R7, or replay `traces.jsonl` and compare
every verdict. `model.py` is these rules as a program, and imports nothing of wend.

## Terms

- A **file** is a name, and `d/x` is in the directory `d`. Two names are two files. Two files
  *touch* if they are one, or one is in the other.
- A **look** at a file is `none` (nothing is there), `hidden` (something may be there, and no
  more can be seen), or `seen (id, size, mtime, ctime)`.
- A **port** of a run has the `files` it may name, its `verbs` (`create`, `write`, `delete`,
  `read`, …), `needs` (it has to be there at the entry: an *input*), `makes` (it says that its
  files are there at the exit) and `searched` (the run looks for files of it that it has not
  named). It is an *output* if it has `create` or `write`, and is *only read* if no port of the
  run changes anything that touches its files.
- A **run** has a step, a key and ports, and three times on the history's clock: `entered`
  (before its first look), `sealing` (before its last looks) and `end`. A run refused at its
  entry is no run: it changed nothing.
- `may y f V`: some port of run `y` has a verb in `V` and a file that touches `f`.
  `changes = {create, write, delete}` and `puts = {create, write}`.

`searched` holds unless the port is declared `partial`, or could name a file of a run with
another key and is not only read, or the filesystem cannot say that a listing failed.

## One file

**R1** `change before after since`, where `since` is when `before` was looked at, or the start of
the run if the file was named only later:

| before | after | change |
|---|---|---|
| none | none | absent |
| none | hidden or seen | created |
| hidden or seen | none | removed |
| either hidden | | unknown |
| seen | differs in id, size or mtime | changed |
| seen | differs in ctime alone | unknown |
| seen | equal, `ctime ≥ since - tick` | unknown |
| seen | equal, older | unchanged |

`tick` is 2 s where mtime and ctime are both whole seconds, and 20 ms elsewhere. `before` is what
the entry saw of an output or of a port that deletes: by the time it is named, a file may have been
set aside, to be put back. Where the entry could not look, it is `hidden`. On a store, equal is
always unknown.

**R2** `ending port kept change by within`, where `by` is that some other run, open at a time after
this one's `entered`, may change the file, and `within` that another port of this run may. Of a
port that is no output:

| port | change | by | ending |
|---|---|---|---|
| only read | unknown, or it is a directory | yes | unverified |
| not only read | removed | yes | unverified |
| | any other | | observed |

Of an output:

| kept | change | by | ending |
|---|---|---|---|
| yes | unchanged | | retained |
| yes | unknown | | unverified |
| yes | any other | | refused |
| no | created, changed | no | produced |
| no | created, changed | yes | unverified |
| no | removed | yes | unverified |
| no | absent, or removed | no | observed |
| no | unknown | | unverified |
| no | unchanged | | refused if it `makes`, otherwise unverified |

A directory that was there, and is the same one, is no output of the run: what is written in it does
not show in it. It is `retained` if kept, with neither `by` nor `within`, and otherwise `unverified`.

## One run

**R3** A run is *sealed*, and has a receipt, if its body did not raise and
1. each file named of a port that `makes` is there at the exit, and each port that deletes has left
   nothing;
2. each file named of a port that is only read looks as it did when it was named;
3. no ending is `refused`;
4. for each searched port the listing at the exit was read in full, and has no file that was not
   named;
5. for each searched port that is an input or only read, each file listed at the entry was named.

Otherwise it is *aborted*, and has none.

**R4** The receipt is each named file's ending, and the ports not searched. It never changes.

## The history

**R5** One run of a step and key is open at a time. `latest` is the last that was entered.

**R6** `doubts x P`, for a sealed run `x` and changes `P p` for some of its ports `p`: every
`(p, y, q)` where `y` is another run with no `end`, or `end > x.sealing`, sealed or aborted, and
port `q` of `y` may change, in a way in `P p`, a file of `p`. The files of `p` are all it may name
if it is searched, and otherwise those named. `x` *stands* if it has none, for all its ports and
all changes.

**R7** `gather step port keys` is every file named of `port` by the latest run of each key, if
each such run
1. is sealed;
2. searched `port` and each of its inputs;
3. has no doubt, for `port` by any change and for its inputs by `create` or `write`;
4. has no ending `unverified` for `port` or its inputs.

5. *rests on* nothing worse, as follows. Take each file `f` that `x` named of an input, or of an
   output that does not `makes`, unless it was not there before or is `retained`: what a run adds to
   is an input, whether or not it says so. Every run
   `y ≠ x` entered before `x.end` that was not over at `x.sealing`, and may put `f`, is refused. Of
   the others, let `w` be the last to end that is sealed and named `f`, or a file that touches it,
   as an output that was there. (Of a directory, take the last for each file in it.) A run that
   ended after `w`, and may have put `f` without saying so, is refused: one aborted, or sealed with
   the port not searched. Then `w` itself has to meet 2 and 4, for the port of `f` and its inputs,
   and in turn 5. The port of `f` is asked about each time, also of a run that was met before by
   another of its files. Where no run wrote `f`, it was there before the history, and is taken as given.

Otherwise it is refused. So is an empty `keys`.

## What follows

Under these **assumptions**: only the runs of the history change files (*closed world*); each
changes what its ports say and nothing else (*declared effects*); none does after its `end`
(*effects end with the run*); two names are two files (*lexical identity*); a write moves ctime to
a later value or, within one tick, leaves it `≥ since - tick` (*clock within a tick*); and nothing
but a write moves a file's mtime (*times not set by hand*).

- **T1** If an ending is `produced`, the last write of that file was by this run, after it was
  entered.
- **T2** If an ending is `retained`, the run said `keep`, and nothing wrote the file between the
  entry and the exit. If a file that is only read is `observed`, nothing wrote it, or
  anything in it, between when it was named and the exit.
- **T3** Of a sealed run's searched port, every file that is there at the exit was named; and if
  the port is an input, every one that was there at the entry.
- **T4** While a receipt stands, no file it named and no file of a searched port was written,
  added or removed since the exit.
- **T5** A receipt never changes, and one that has a doubt has one ever after.
- **T6** What `gather` gives is every file of `port` there is that those runs may name, none of
  them unverified, and nothing that is there of their inputs was written since they read it.
- **T7** What those runs read was written before the history, or by a sealed run that searched each
  of its inputs, or was kept by a sealed run; and so, in turn, of what the runs that wrote it read.
  The last sealed run before that had it as an output did not leave it `unverified`.

What does *not* follow, and is claimed nowhere: that a file's contents are right, that a kept
file is up to date, that a run read all that is in a directory it took as one input, that what
an output was made from is itself up to date more than one step back, that `keys` are all the keys there are, that a file which
should have been among the inputs was not deleted, or never written by a run that failed, or anything from a `partial` port
other than about the files named.

`python experiments/data_steps/model.py 2000` holds T1 to T7 against random worlds, and shows
that each of the first three assumptions is needed.

## Traces

One JSON object a line: `{"id", "events"}`. `null` is `none`, `[]` is `hidden`, and
`[id, size, mtime, ctime]` is `seen`. `id` is a text; times are ns from the start of the trace.

| `do` | fields | verdict |
|---|---|---|
| `enter` | `run`, `step`, `key`, `ports` (name to `files`, `verbs`, `needs`, `makes`, `searched`), `found` (port to file to look) | |
| `exit` | `run`, `raised`, `named` (each `port`, `file`, `folder`, `keep`, `before`, `since`, `after`), `listing` (port to files, or `null`: could not be read) | `sealed`, and then `endings` (`[port, file, ending]`) and `unsearched` |
| `since` | `run` | `doubts` (`[port, run, port]`) |
| `gather` | `step`, `port`, `of` (keys) | `files`, or `null`: refused |

The clock ticks at each `enter`, at the start of each `exit` and at its end. `record.py` makes
such traces by running wend on the disk.
