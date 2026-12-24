"""How much shorter factored layouts are, on real listings, and that nothing is lost.

    uv run python bench/infer_layouts.py [--held-out | --confirm] [--check] [--show] [NAME ...]

Infers each listing of ``bench/layouts`` (see ``fetch.py`` there) with and
without ``factor=True``, and prints the number of layouts, their description
length in symbols (what factoring minimises), and two sizes it does not
look at: the length of the schema as Python source, and of that gzipped.

``--check`` also creates each tree, and compares the two schemas:
- the factored layouts' members are the plain layouts: patterns up to field
  names, kinds, counts, cardinalities and field statistics;
- every path, and as many altered paths, has as many readings in both;
- after files are deleted, added, renamed and replaced by directories, both
  schemas' declarations, and the factored one's source, report the same
  problems at the same places.
"""

import gzip
import os
import random
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from wend._factor import cost
from wend.infer import infer
from wend.schema import from_inferred


HERE = Path(__file__).parent / "layouts"


def listing(file):
    return gzip.decompress(file.read_bytes()).decode().splitlines()


def size(schema):
    slots = [lay.expr.params[n] for lay in schema.layouts for n in lay.each]
    source = from_inferred(schema).source().encode()
    return (
        len(schema.layouts),
        cost((lay.expr for lay in schema.layouts), slots),
        len(source),
        len(gzip.compress(source, 9, mtime=0)),
    )


def anonymous(lay):
    """A layout without its field names, which a family may change."""
    names = {n: f"_{i}" for i, n in enumerate(lay.expr.params)}
    stats = [
        (f.type, f.count, f.distinct, f.min, f.max, f.sample)
        for f in lay.fields.values()
    ]
    e = lay.rename(**names).expr
    return (e.pattern, lay.kind, lay.count, lay.cardinality.value, repr(stats))


def altered(paths, rnd):
    """Paths near the observed ones: a changed character, suffix or parent."""
    out = []
    for p in paths:
        q = rnd.choice(paths)
        i = rnd.randrange(len(p))
        out.append(
            rnd.choice(
                [
                    p[:i] + rnd.choice("a0_.") + p[i + 1 :],
                    p + ".gz",
                    p.rpartition("/")[0] + "/" + q.rpartition("/")[2],
                    q.rpartition(".")[0] + "." + p.rpartition(".")[2],
                ]
            ).strip("/")
        )
    return [p for p in out if "//" not in p and p]


def problems(cls, root):
    """Kinds and places. A place where a path is missing is shown as its
    pattern, whose field names a family may change."""
    found = cls(root).validate().problems
    return Counter((p.kind, re.sub(r"\{\w+", "{", p.path)) for p in found)


def check(paths, plain, factored, rnd):
    a = Counter(map(anonymous, plain.layouts))
    assert a == Counter(map(anonymous, factored.expanded().layouts))
    assert sum(lay.count for lay in factored.layouts) == factored.total
    some = rnd.sample(paths, min(len(paths), 600))
    for p in some + altered(some, rnd):
        x, y = plain.match(p), factored.match(p)
        assert len(x) == len(y), p
        assert sorted(lay.kind for lay, _ in x) == sorted(lay.kind for lay, _ in y)
    ns = {}
    exec(from_inferred(factored).source(), ns)  # noqa: S102 - generated above
    classes = from_inferred(plain), from_inferred(factored), ns["Inferred"]
    found = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        for p in paths:
            Path(tmp, p).parent.mkdir(parents=True, exist_ok=True)
            Path(tmp, p).touch()
        hidden = any(part[0] == "." for p in paths for part in p.split("/"))
        for cls in classes:
            cls.hidden = hidden
            assert cls(tmp).validate().ok
        few = rnd.sample(paths, min(len(paths), 40))
        for k, p in enumerate(few):
            at = Path(tmp, p)
            if k % 4 == 0:
                at.unlink(missing_ok=True)
            elif k % 4 == 1 and at.exists():
                to = at.with_name(rnd.choice(paths).rpartition("/")[2])
                if not to.is_dir():
                    at.rename(to)
            elif k % 4 == 2:
                at.with_name("x" + at.name).touch()
            elif at.exists():
                at.unlink()
                at.mkdir(exist_ok=True)
        # and one file name gone everywhere
        name = os.path.basename(rnd.choice(paths))
        for at in list(Path(tmp).rglob(name)):
            if at.is_file():
                at.unlink()
        want = problems(classes[0], tmp)
        assert want
        for cls in classes[1:]:
            got = problems(cls, tmp)
            assert got == want, (list(got - want)[:5], list(want - got)[:5])
        found.update({k: 0 for k, _ in want})
        for (k, _), n in want.items():
            found[k] += n
    return dict(sorted(found.items()))


def main(argv):
    names = [a for a in argv if not a.startswith("--")]
    split = (
        "held_out"
        if "--held-out" in argv
        else "confirm"
        if "--confirm" in argv
        else "dev"
    )
    print(
        f"{'corpus':<22}{'paths':>6} {'layouts':>11} {'symbols':>13} "
        f"{'source chars':>15} {'gzipped':>13} {'infer ms':>11}"
    )
    totals = Counter()
    for file in sorted((HERE / split).glob("*.txt.gz")):
        name = file.name.removesuffix(".txt.gz")
        if names and name not in names:
            continue
        paths = listing(file)
        ms = {}
        for factor in (False, True):
            best = float("inf")
            for _ in range(3):
                t = time.perf_counter()
                schema = infer(paths, factor=factor)
                best = min(best, time.perf_counter() - t)
            ms[factor] = 1e3 * best
            if factor:
                factored = schema
            else:
                plain = schema
        rows = list(zip(size(plain), size(factored), strict=True))
        for i, (x, y) in enumerate(rows):
            totals[i, 0] += x
            totals[i, 1] += y
        cells = [f"{x}→{y}" for x, y in rows]
        print(
            f"{name:<22}{len(paths):>6} {cells[0]:>11} {cells[1]:>13} "
            f"{cells[2]:>15} {cells[3]:>13} {ms[False]:>5.0f}→{ms[True]:.0f}",
            flush=True,
        )
        if "--show" in argv:
            print(factored)
        if "--check" in argv:
            found = check(paths, plain, factored, random.Random(0))
            print(f"{'':<22}same members, readings and problems: {found}", flush=True)
    cells = [f"{totals[i, 0]}→{totals[i, 1]}" for i in range(4)]
    print(f"{'total':<28} {cells[0]:>11} {cells[1]:>13} {cells[2]:>15} {cells[3]:>13}")


if __name__ == "__main__":
    main(sys.argv[1:])
