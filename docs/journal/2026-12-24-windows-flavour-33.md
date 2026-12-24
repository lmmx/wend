# 2026-12-24: A Windows flavour (#33)

`P(x, flavour="windows")` and `T(t"...", flavour="windows")` make expressions that follow
Windows rules on every host. SEMANTICS §16 states the rules. This entry records why the
API has this shape, what each rule rests on, how it is checked, and what is left.

Labels: **[Fact]**, **[Measured]**, **[Proven]**, **[Definition]**. pathlib facts were read
off CPython 3.14.6 and 3.15.0b4, which agree. `W` is `PureWindowsPath`.

## 1. Which API

**[Fact]** Four things differ before a path is rendered, so an expression must know its
flavour when it is built:

| | POSIX | Windows |
|---|---|---|
| names in the literal `a\b` | 1 | 2 |
| `P("a") / "C:/x"` | `a/C:/x` | `C:\x` |
| `P("a").with_name("b\\c")` | allowed | not a name |
| `P("C:/x")` is absolute | no | yes |

| candidate | what it does to these |
|---|---|
| chosen at `render(flavour=...)` | the structure is fixed by then: refuted by all four |
| chosen by the host, as `pathlib.Path` is | one program describes different paths on two hosts, and no test on one host shows the other's |
| inferred from the text (`C:`, `//srv/share`, `\`) | changes what `P("C:/x")`, `P("//srv/x")` and `P("a\\b")` mean today, on every host |
| inferred from a `PureWindowsPath` operand | changes `P(PureWindowsPath("a/b"))`, today the one name `a\b`; and `W` operands reach joins far from where the expression is made |
| a subclass of `PathExpr` | passes every `isinstance(x, PathExpr)`, so code that knows only POSIX rules accepts it |
| a class beside `PathExpr` | copies every operation and every overload |
| **a field, given by keyword** | none of these. A POSIX expression stores nothing new, so old pickles load |

**[Fact]** #33's decision has Windows "explicit, or implied by a drive or UNC root". The second
half is not implemented: it is the third row, and would change POSIX expressions that are
valid today without saying so.

**[Definition]** A field is as silent as a subclass, so the default is closed: `_coerce` makes
POSIX expressions unless told otherwise and refuses one of another flavour, and what has only
POSIX rules calls `refuse_windows` (§16.8). `windows_contract_test.py` holds a list of those
entry points, each of which must raise `FlavourError`.

## 2. Where pathlib could not be followed

The rules are those of `W`, with the exceptions below.

**[Measured] An open anchor takes the next name.** `W("//srv") / "seg"` is `\\srv\seg\`,
with no name. So are `W("//?/C:") / x` and `W("//srv//x") / y`. A template
`t"{root}/{user}"` with `root="//srv"` would let `user` choose the share. §16.1 refuses such
anchors, in literals and in values.

**[Measured] `/` is not a function of the paths it joins.** `W("//s/h") == W("//s/h/")`, but:

| | `W(a) / b` | `W(a) / W(str(b))` |
|---|---|---|
| `a="//s/h/x"`, `b=W("//s/h")` | `\\s\h\x` | `\\s\h\` |
| `a="C:/x"`, `b=W("y") / W("C:z")`, which is `C:z` | `C:\x\y\z` | `C:\x\z` |

`PurePath` keeps the texts it was made from and joins those. wend holds values, so §16.2
joins values. The fuzzer found this: the reference evaluator used `/` and disagreed with wend.

**[Measured] pathlib converts between flavours.** `W("a") / PurePosixPath("b\\c")` has three
names where the operands had two. §16.6 refuses.

**[Measured] Checking values is not enough.** `x=".. "` renders `t"{x}.txt"` as `.. .txt`, a
storable name, whose `with_suffix("")` is `.. `, which is not. So §16.3 checks the names that
operations make as well as those that values make.

**[Measured] Lower case is not a homomorphism.** pathlib compares `str(p).lower()`, and
`str.lower` writes a capital sigma by its place in a word: `W("aΣ") == W("aς")`, and
`W("C:Σ") != W("C:σ")`. A matcher that compares names one by one would disagree with pathlib.
Matching searches with `loose`, which takes one form of sigma, is a homomorphism (tested over
every code point), and is implied by equality. It then verifies with `W`'s own `==`.

## 3. Discovery asks the disk

**[Fact]** No lexical rule decides whether `chunk_1.csv` finds `CHUNK_1.CSV`. NTFS compares by
an upper-case table stored in the volume, and a directory can be case-sensitive by itself.

**[Definition]** §16.10: a binding is found when the filesystem opens the path it renders to.
Names are matched lexically; then a name spelled another way is looked up. That gives both
answers without asking what kind of directory it is. Where a directory lists two names that
are lexically one, each is found by its exact spelling only, since a lookup does not say
which entry it found.

**[Fact]** `os.DirEntry.is_symlink()` is False for a directory junction, and
`is_dir(follow_symlinks=False)` is True. A walk that follows no links would follow it, and a
junction can point above itself. Discovery counts junctions as links, as `os.walk` has since
3.12.

## 4. How it is checked

**[Fact]** One reference evaluator, two sets of rules. `contract_test.py`'s evaluator takes a
`Rules`; the Windows ones are written from §16's tables and share no code with `_flavour`,
nor `ntpath.isreserved`. The POSIX terms, environments and assertions are as they were.

| file | what it checks | hosts |
|---|---|---|
| `windows_contract_test.py` | render, compile and bind against the evaluator; containment; anchors, joins, refusals | all |
| `windows_match_test.py` | `match_all` against every binding of small domains, for 25 templates; random terms | all |
| `windows_glob_test.py` | `glob` against brute force, on a model of a Windows volume with case-sensitive directories and coexisting names | all |
| `windows_host_test.py` | §16's statements about Windows: what the host makes of a name, streams, junctions, real case-sensitive directories | Windows |

**[Measured]** On a Windows host (Server 2025, 10.0.26100, CPython 3.14), the four files pass.
`GetFullPathNameW` leaves every storable name tried as it is, and over 1,000 of them are
created and listed as written. It reads the others so, below `C:\base\d`:

| name | read as |
|---|---|
| `..\up` | `C:\base\up` |
| `a.`, `a `, `a. .` | `C:\base\d\a` |
| `.. `, `...` | `C:\base\d` |
| `NUL` | `\\.\NUL` |

A directory that `fsutil` made case-sensitive, a junction to its own parent, and a file's
stream behave as §16.3 and §16.10 say.

**[Measured]** The whole suite was run there once. The POSIX contract, matching (exhaustive,
too), `relate` and Polars tests pass, so POSIX expressions are lexical on Windows as well. 66
tests of other files fail and 10 files do not import. They use POSIX expressions with the
host's own disk and `Path`, or import `fcntl`. `POSIX_HOST` in `tests/conftest.py` lists them;
CI on Windows does not run them, and the report's header names them.

**[Measured]** Twenty-four mutations of the Windows code, one at a time: 16 failed a test at
once. Of the eight that survived:
- five changed code that later checks made redundant. Four were deleted; the fifth, the test
  for trailing dots and spaces, repeats `ntpath.isreserved` and stays for its message;
- three removed cases that `_invert` tries. Tests of types that read or keep one case were
  added, and removing them now fails.

**[Measured]** What POSIX expressions pay, as the least of eight interleaved runs on this
(noisy) machine, before and after:

| | before, µs | after, µs |
|---|---|---|
| `P("a/b/c.txt")` | 0.64 | 0.77 |
| `x / "b" / "c"` | 3.50 | 3.70 |
| a template of three fields | 1.84 | 2.08 |
| `bind` of two parameters | 7.85 | 8.58 |
| `render`, compiled | 4.80, 0.91 | 4.94, 0.93 |
| `match`, by its fast path | 3.24 | 3.28 |

## 5. Found on the way, not changed

Defects of POSIX expressions, on master before this change. Correcting them changes what
POSIX expressions accept, so they are left for issues of their own.

**[Measured]**
- `bind` did not check a parameter nested in a format spec, where `render` does. The Windows
  contract found it, and #138 had corrected it on master by the time this was merged.
- `oracle_test.py::test_partial_binding_commutes` can fail:
  `((root.with_stem("")) / sub).parent` with `sub="."` raises when rendered at once, and gives
  `/mnt` when `sub` is bound first.
- `relate_test.py::test_a_depth_counts_the_segments_rendered` can fail:
  `P("a").relative_to(p).parent` with `p="a"`. #149 has since corrected it on master.
- `lang_oracle_test.py::test_relate_agrees_with_the_shared_oracle` can fail:
  `(P("a") / f).with_stem(".")` renders no path, since pathlib refuses the name. `relate`
  says it is always the same as itself, and the oracle says never.

The second and the last are still open. Only some random seeds find them. The last gives the
same two answers on master without this change.

## 6. Missing

- `flavour` implied by a drive or a UNC root (§1).
- `portable=True`, the naming policy of #33's third decision.
- A check of a POSIX expression's values when it is resolved on a Windows host. Its segment
  accepts `..\x`, which Windows reads as two names. §16.7 states it.
- Windows rules for conditions, unions, queries, schemas, `Lens`, `relate`, `EffectGraph` and
  Polars, which refuse Windows expressions; and for `infer`, which returns POSIX ones.
- A default is checked by POSIX rules where it is declared (§3.1), before any expression gives
  a flavour, so `Absolute("p", default="C:\\x")` is rejected.
- A regex plan for matching, and generated code for rendering: Windows expressions use the
  full search and the interpreter.
