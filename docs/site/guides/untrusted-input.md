---
description: "Store uploads, unpack archives and read configured paths without letting a name chosen by someone else lead out of the directory you meant. What wend refuses, and what it can't protect you from."
---

# Accept file names from users

A web service stores what people upload. An import job unpacks the archives they send. A config file names more files to read. In all three,
text that somebody else chose becomes part of a path, and `..` in the wrong place reaches files you never meant to touch.

For each kind of value, this guide declares how far it may lead. A name that would go further is then refused as the path is made. That
settles where the path *points*. It doesn't settle whether the name is a sensible one, whether the file is already there, or what is on the
disk. The [last section](#what-is-and-is-not-a-sandbox) lists what is left for you to handle, so read it before you rely on the rest.

It needs Python 3.14 and wend, with no extras, and is written for Linux and macOS. Run the examples in order, in an empty directory. If
`Param` and `P` are new to you, the [quickstart](../getting-started/quickstart.md) introduces them.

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

An upload should be one file in the user's directory. `filename` can only be that, because of where it stands: a gap *after the start* of an
expression accepts exactly one piece of a path. Try some hostile names, and some careless ones:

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

The gap at the *start* is different. It says where everything lives, so it accepts any path at all:

```pycon
>>> (filename / "notes.txt").render(filename="/etc")
'/etc/notes.txt'
```

Here that gap is `root`, and its value comes from you. Never let a user's text be the first thing in a path, unless you also say [what it must
stay inside](#path-and-absolute-parameters-under).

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

## A good name may already be taken {#name-collisions}

Ada uploads `cv.pdf` today and another `cv.pdf` next month. Both names are allowed, and both make the same path. If you open it for writing,
the second replaces the first. Open it with `"x"` instead, which fails if the file is there:

```python
def store(user, filename, content):
    path = upload.resolve(root="srv", user=user, filename=filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as f:
        try:
            f.write(content)
        except BaseException:
            path.unlink()  # half an upload would block the next try
            raise
```

```pycon
>>> store("ada", "cv.pdf", b"first")
>>> store("ada", "cv.pdf", b"second")
Traceback (most recent call last):
  ...
FileExistsError: [Errno 17] File exists: 'srv/uploads/ada/cv.pdf'
```

For a public service there is a safer design, which is not to use their name for the file at all. Store it under a name you generate, such as
`uuid.uuid4().hex`, and keep what the user called it in your database, to show them later. Then collisions, odd characters and
misleading endings stop being questions about your disk. The gap still does its job for the parts you can't generate, such as `user`.

## A name inside an archive: down, and never up {#nested-names-subpath}

Files in an archive have directories of their own, so one piece isn't enough. A [`SubPath`][wend.SubPath] accepts any number, but no `..`
and nothing absolute. Here is an archive with a directory and two honest files in it, and two that aim elsewhere:

```python
import zipfile

with zipfile.ZipFile("upload.zip", "w") as zf:
    zf.mkdir("docs")
    zf.writestr("docs/readme.txt", "hello\n")
    zf.writestr("docs/img/logo.svg", "<svg/>\n")
    zf.writestr("../../.bashrc", "echo hi\n")
    zf.writestr("/etc/cron.d/job", "* * * * * root true\n")
```

Unpack it through an expression, and skip what is refused. `Under("extracted")` says that the result must stay in `extracted`, and `check` looks
on the disk for a link there that leads out of it. An archive also lists its directories, which have no contents to write:

```python
from wend import SubPath, Under

member = (P("extracted") / SubPath("member")).requires(Under("extracted"))


def extract(archive):
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            try:
                path = member.check(member=info.filename)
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

For a zip file, Python's own `ZipFile.extractall` also stays inside its directory. It does so by dropping the `..` and writing the file
anyway, under a name that the archive didn't give. Refusing lets you see that something was wrong, and works for names from any source.

Either way, some things are left to you. Unpack each archive into a new directory, or a file from one can replace a file from another. Nothing
limits how *large* the contents are. And a member can still fail to be written, if its name is too long or is already a directory. That
raises an `OSError` partway through, so throw the directory away and don't keep half an archive.

A sub-path can also be *empty*, and then the path is the directory itself. Change the suffix of that, and you have renamed the
directory. [`Under`][wend.Under] refuses this too, if you declare it on the result:

```pycon
>>> backup = (P("extracted") / SubPath("member")).with_suffix(".bak")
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
>>> from wend import AnyPath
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

[`ContainmentError`][wend.ContainmentError] is a kind of `InvalidBindingError`, so one `except ValueError` catches every name that wend refuses on
this page.

## What this doesn't protect you from {#what-is-and-is-not-a-sandbox}

Everything so far decides where a path *points*, from its text. These are still yours to deal with:

- **Names that are allowed and unwelcome.** `.htaccess`, `shell.php`, `-rf`, a name with a line break in it and a name too long for the disk are
  each one piece of a path, so they are accepted. If your files are served or listed, use names you generate, or
  [a list of what you accept](#a-fixed-set-of-values-choices).
- **What is in the file:** its size, its real type, and how far an archive expands.
- **Names that are taken,** [as above](#name-collisions).
- **Windows.** wend splits paths at `/`, as Linux and macOS do. A backslash is an ordinary character to it, so `..\..\x` is one
  piece. On Windows it is three. [Windows paths aren't covered by wend's
  contract](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md) yet, so don't rely on this page there.
- **The disk:** links that lead outside, and files that change after you look. The rest of this section is about those.

### A link that leads outside {#symlinks}

A symbolic link can lead anywhere, whether an attacker made it or a colleague did last year. Suppose there is one in Ada's directory:

```python
import os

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

So `store` and anything else that opens these files should use `check`, with an `Under`, and not `resolve`.

The path is held to the directory you named, and no closer. A link from Ada's directory into Bob's is still inside `uploads`, so it passes. Adding
`Under(P(root) / "uploads" / user)` catches a link *in* Ada's directory. Keep the first one as well, because if Ada's directory is *itself* a link,
the second follows it and is satisfied wherever it leads. Neither notices that Ada's whole directory is a link to Bob's. The dependable way to keep links out is not
to let anyone create them there.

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
