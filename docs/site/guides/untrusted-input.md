---
description: "Store uploads, unpack archives and read configured paths without letting a name chosen by someone else lead out of the directory you meant. What wend refuses, and what it can't protect you from."
---

# Accept file names from users

A web service stores what people upload. An import job unpacks the archives they send. A config file names more files to read. In all three,
text that somebody else chose becomes part of a path, and `..` in the wrong place reaches files you never meant to touch.

For each kind of value, this guide declares how far it may lead. A name that would go further is then refused as the path is made. That
deals with the *text* of the path. The last section is about what text can't show, which is where the disk itself has been arranged to
mislead you.

It needs Python 3.14 and wend, with no extras. Run the examples in order, in an empty directory.

## Put the name in a gap, and don't join it {#bind-never-join}

`pathlib` joins whatever it is given:

```pycon
>>> from pathlib import Path
>>> name = "../../../etc/passwd"
>>> Path("srv/uploads") / "ada" / name
PosixPath('srv/uploads/ada/../../../etc/passwd')
```

In wend, leave a gap for the name, and fill it in:

```python
from wend import P, Param

root, user, filename = Param("root"), Param("user"), Param("filename")
upload = P(root) / "uploads" / user / filename
```

```pycon
>>> upload.render(root="srv", user="ada", filename="cv.pdf")
'srv/uploads/ada/cv.pdf'
>>> upload.render(root="srv", user="ada", filename=name)
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: filename='../../../etc/passwd' is not a single path segment; declare 'filename' with SubPath('filename') to bind multi-segment paths
```

The gap is what makes the difference. If you join the text yourself, wend takes it for part of your program and trusts it:

```pycon
>>> P("srv/uploads") / "ada" / name
PathExpr('srv/uploads/ada/../../../etc/passwd')
```

So the rule for everything that follows is: a value from outside is *bound*, and never joined.

## A file name: one piece, whatever it contains {#one-directory-entry-segments}

An upload should be one file in the user's directory. A gap after the start of an expression accepts exactly one piece of a path. Try some
hostile names, and some careless ones:

```pycon
>>> from wend import InvalidBindingError
>>> for name in ["cv.pdf", "a/b.pdf", "/etc/passwd", "..", "", "x\x00y"]:
...     try:
...         print("ok:", upload.render(root="srv", user="ada", filename=name))
...     except InvalidBindingError as e:
...         print("rejected:", e)
ok: srv/uploads/ada/cv.pdf
rejected: filename='a/b.pdf' is not a single path segment; declare 'filename' with SubPath('filename') to bind multi-segment paths
rejected: filename='/etc/passwd' is not a single path segment; declare 'filename' with SubPath('filename') to bind multi-segment paths
rejected: filename='..' is not a valid path segment
rejected: filename='' is not a valid path segment
rejected: filename='x\x00y': contains NUL
```

[`InvalidBindingError`][wend.InvalidBindingError] is a `ValueError`, so you can catch either.

The same goes for a gap inside a name, where the ending is yours and the rest is theirs:

```pycon
>>> from wend import T
>>> stem = Param("stem")
>>> avatar = P(root) / "avatars" / user / T(t"{stem}.png")
>>> avatar.render(root="srv", user="ada", stem="../../x")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: {stem} formats '../../x' to '../../x', which contains a separator
```

## A name inside an archive: down, and never up {#nested-names-subpath}

Files in an archive have directories of their own, so one piece isn't enough. A [`SubPath`][wend.SubPath] accepts any number, but no `..`
and nothing absolute. Here is an archive with two honest files and two that aim elsewhere:

```python
import zipfile

with zipfile.ZipFile("upload.zip", "w") as zf:
    zf.writestr("docs/readme.txt", "hello\n")
    zf.writestr("docs/img/logo.svg", "<svg/>\n")
    zf.writestr("../../.bashrc", "echo hi\n")
    zf.writestr("/etc/cron.d/job", "* * * * * root true\n")
```

Unpack it through an expression, and skip what is refused:

```python
from wend import SubPath

member = P("extracted") / SubPath("member")


def extract(archive):
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            try:
                path = member.resolve(member=info.filename)
            except InvalidBindingError as e:
                print("skipped:", e)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zf.read(info))
            print("wrote:", path)
```

```pycon
>>> extract("upload.zip")
wrote: extracted/docs/readme.txt
wrote: extracted/docs/img/logo.svg
skipped: member='../../.bashrc' must not contain '..'
skipped: member='/etc/cron.d/job' must be a relative path
```

A name with `..` in it is refused even if it would have come out in the right place, as `a/../b` would.

There is one trap. A sub-path can be *empty*, and then the path is the directory itself. Change the suffix of that, and you have renamed the
directory. Declaring [`Under`][wend.Under] on the result refuses it:

```pycon
>>> from wend import Under
>>> backup = member.with_suffix(".bak")
>>> backup.render(member="")
'extracted.bak'
>>> backup.requires(Under("extracted")).render(member="")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: 'extracted.bak' is not under 'extracted' (required: Under('extracted'))
```

## One of a few known values {#a-fixed-set-of-values-choices}

If you know every value that makes sense, list them. This is the strictest rule, and often the simplest:

```pycon
>>> from wend import Segment
>>> area = Segment("area", choices={"avatars", "documents"})
>>> stored = P(root) / area / user / filename
>>> stored.render(root="srv", area="documents", user="ada", filename="cv.pdf")
'srv/documents/ada/cv.pdf'
>>> stored.render(root="srv", area="config", user="ada", filename="cv.pdf")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: area='config': not one of {'avatars', 'documents'}
```

## A whole path: say what it must stay inside {#path-and-absolute-parameters-under}

A config file may name a file anywhere under `/data`, or give an absolute path to an export directory. These gaps accept a complete path, which
could lead anywhere. [`Under`][wend.Under] says where the result has to be:

```pycon
>>> from wend import AnyPath, Under
>>> extra = (P(root) / AnyPath("rel")).requires(Under(P(root)))
>>> extra.render(root="/data", rel="lookups/zones.csv")
'/data/lookups/zones.csv'
>>> extra.render(root="/data", rel="/etc/passwd")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: '/etc/passwd' is not under '/data' (required: Under('{root}'))
>>> extra.render(root="/data", rel="lookups/../../etc/passwd")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: '/data/lookups/../../etc/passwd' is not under '/data' (required: Under('{root}'))
```

Again, `..` after the base is refused even when it would stay inside. It works for an absolute path too:

```pycon
>>> from wend import Absolute
>>> export = P(Absolute("export")).requires(Under(P("/data/exports")))
>>> export.render(export="/data/exports/2026-10")
'/data/exports/2026-10'
>>> export.render(export="/etc")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: '/etc' is not under '/data/exports' (required: Under('/data/exports'))
>>> export.render(export="exports/2026-10")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: export='exports/2026-10' must be an absolute path
```

[`ContainmentError`][wend.ContainmentError] is a kind of `InvalidBindingError`, so one `except ValueError` catches every refusal on this
page.

## What the text of a path can't show {#what-is-and-is-not-a-sandbox}

Everything so far is settled by reading the path, so it holds for every path you render. The disk can still surprise you.

### A link that leads outside {#symlinks}

Suppose that something has put a symbolic link in the uploads directory:

```python
import os

Path("srv/uploads/ada").mkdir(parents=True)
Path("srv/uploads/ada/cv.pdf").write_text("%PDF\n")
Path("private").mkdir()
Path("private/key.pem").write_text("secret\n")
os.symlink(os.path.abspath("private"), "srv/uploads/ada/keys")
```

The path's text is innocent, and `render` accepts it. [`check`][wend.PathExpr.check] follows the link, and refuses:

```pycon
>>> files = (P(root) / "uploads" / user / SubPath("file")).requires(
...     Under(P(root) / "uploads")
... )
>>> files.render(root="srv", user="ada", file="keys/key.pem")
'srv/uploads/ada/keys/key.pem'
>>> files.check(root="srv", user="ada", file="keys/key.pem")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: 'srv/uploads/ada/keys/key.pem' resolves outside 'srv/uploads' (required: Under('{root}/uploads'))
>>> files.check(root="srv", user="ada", file="cv.pdf")
PosixPath('srv/uploads/ada/cv.pdf')
```

### A file that changes after you look {#checks-are-point-in-time}

`check` is right about the moment it ran. If another program can write to the same directory, it can swap a file for a link between your check and
your `open`. wend has no defence against that, and doesn't claim one. If someone hostile can change the disk while you work, you need the operating
system's help: separate users, containers, or opening files relative to a directory you already hold open.

### What a search follows {#globs-symlink-policy}

[`glob`][wend.PathExpr.glob] doesn't go into linked directories below the fixed part of a path. With `kind="file"` it leaves links out altogether:

```pycon
>>> listing = P(root) / "uploads" / user / Param("name")
>>> [m.path for m in listing.glob(root="srv")]
['srv/uploads/ada/cv.pdf', 'srv/uploads/ada/keys']
>>> [m.path for m in listing.glob(root="srv", kind="file")]
['srv/uploads/ada/cv.pdf']
```

This keeps a search from wandering off. It doesn't make the files it finds safe to open later, for the reason above.

## Where this leads

- [What a value may do to a path](../concepts/parameters.md): the rules behind the four kinds of gap.
- [What wend promises](../concepts/guarantees.md): how these refusals compare with wend's other answers.
- SEMANTICS.md
  [§8](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#8-what-is-guaranteed-by-construction-and-what-is-only-tested) says how
  each rule is guaranteed or tested, and [§10](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#10-conditions) defines `Under`.
- API reference: [`Segment`][wend.Segment], [`SubPath`][wend.SubPath], [`AnyPath`][wend.AnyPath],
  [`Absolute`][wend.Absolute], [`Under`][wend.Under], [`InvalidBindingError`][wend.InvalidBindingError],
  [`ContainmentError`][wend.ContainmentError].
