"""The contract for Windows expressions (docs/SEMANTICS.md §16.1 to §16.8).

The obligations of tests/contract_test.py, against the same reference evaluator
under the rules `WINDOWS`. Everything here is lexical, so it runs on every host and
gives one answer; where the host is Windows, the containment test also asks Windows.
"""

from __future__ import annotations

import copy
import ntpath
import os
import pickle
from pathlib import (
    Path,
    PosixPath,
    PurePath,
    PurePosixPath,
    PureWindowsPath,
    WindowsPath,
)
from string.templatelib import Interpolation, Template

import pytest
from contract_test import (
    CONV_SPECS,
    COUSINS,
    DN,
    DROOT,
    DSEG,
    DW,
    LITERALS,
    NAMES,
    ROOT,
    SEG,
    SETTINGS,
    SIBLINGS,
    STEMS,
    SUB,
    SUFFIXES,
    TEMPLATES,
    WID,
    WINDOWS,
    N,
    W,
    _storable,
    build,
    elimination_free,
    envs,
    ref_outcome,
    terms_over,
    wend_outcome,
)
from hypothesis import event, example, given
from hypothesis import strategies as st

from wend import (
    Absolute,
    AnyPath,
    Exists,
    File,
    FlavourError,
    InvalidBindingError,
    Lens,
    P,
    Param,
    PathOperationError,
    Query,
    Step,
    SubPath,
    T,
    U,
    Under,
    compile_many,
    relate,
)
from wend._flavour import name_problem


# -- terms and values that read differently on Windows ---------------------------

WIN_LITERALS = [
    *LITERALS,
    "a\\b",
    "C:\\d",
    "C:/d/e.txt",
    "c:",
    "C:r",
    "C:..",
    "D:x\\y",
    "\\r",
    "/",
    "//srv/share",
    "\\\\SRV\\share\\k",
    "\\\\?\\C:\\v",
    "//srv",
    "//srv//x",
    "///x/y",
    "x:y",
    "./x:y",
    "xx:y",
    "nul",
    "a. ",
    "q.t:s.u",
]
WIN_TEMPLATES = [
    *TEMPLATES,
    t"C:{SEG}",
    t"C:\\t\\{SEG}\\{W}.csv",
    t"\\{W}\\q",
    t"//srv/share/{SEG}",
    t"//srv/share{W}",
    t"//{W}/share/x",
    t"{W}:",
    t"nul.{W}",
    t"{W} ",
    t"a:b/{SEG}",
    t"./a:b/{SEG}",
    t"c{N:>{WID}}",
    t"\\\\?\\UNC\\s\\h\\{SEG}",
]
WIN_SUFFIXES = [*SUFFIXES, ".a:b", ".a\\b", ". ", ".t"]
WIN_NAMES = [*NAMES, "C:x", "a\\b", "x.", "NUL", "aux.c", "x:y", "OK"]
WIN_STEMS = [*STEMS, "con", "a\\b", "s:t", "s "]
WIN_SIBLINGS = [*SIBLINGS, "D:x", "\\x", "C:y", "a\\b", "//s/h/x"]
WIN_COUSINS = [*COUSINS, "..\\o", "C:x", "\\x", "/abs", "x:y", "./x:y"]
win_terms = terms_over(
    WIN_LITERALS,
    WIN_TEMPLATES,
    WIN_SUFFIXES,
    [*WIN_NAMES, W],
    [*WIN_STEMS, W],
    WIN_SIBLINGS,
    WIN_COUSINS,
)

win_hostile = st.one_of(
    st.text(alphabet="aC:./\\ ", max_size=5),
    st.sampled_from(
        [
            "..\\x",
            ".. ",
            ".. .t",
            "C:x",
            "C:\\x",
            "C:",
            "\\x",
            "f:s",
            "nul",
            "CON.txt",
            "com¹",
            "NUL .x",
            "a.",
            "a ",
            "a|b",
            "a\x1fb",
            "\\\\s\\h",
            "\\\\s",
            "//s/h/x",
            "\\\\?\\C:\\x",
            "a\\..\\b",
            "a\\b",
        ]
    ),
    st.builds(PureWindowsPath, st.sampled_from(["p", "q/r", "C:/abs", "C:z"])),
)
_paths = st.sampled_from(
    ["C:\\mnt", "c:/m/n", "C:", "D:rel", "\\r", "//s/h", "//s/h/k", "rel", ".", ""]
)


def _hostile(e: st.SearchStrategy) -> st.SearchStrategy:
    return st.one_of(e, win_hostile)


# contract_test's environments, with some values replaced by Windows ones.
win_envs = st.builds(
    lambda env, more: {**env, **more},
    envs,
    st.fixed_dictionaries(
        {},
        optional={
            "root": _hostile(_paths),
            "any": _hostile(_paths),
            "abs": _hostile(_paths),
            "droot": _hostile(_paths),
            "dabs": _hostile(_paths),
            "seg": win_hostile,
            "sub": _hostile(st.sampled_from(["a\\b", "a/b\\c", "k"])),
            "dsub": win_hostile,
            "dseg": win_hostile,
            "w": win_hostile,
            "ds": win_hostile,
        },
    ),
)


@SETTINGS
@given(win_terms, win_envs)
def test_windows_contract(term, env):
    """§6's obligations 1, 2, 3 and 5 under §16, interpreted, compiled and bound."""
    ref = ref_outcome(term, env, WINDOWS)
    event(f"reference: {ref[0]}")
    try:
        expr = build(term, "windows")
    except (PathOperationError, TypeError, ValueError) as e:
        event("construction rejected")
        assert ref[0] != "ok", (
            f"wend rejected {term} at construction ({e!r}); reference gave {ref[1]}"
        )
        return
    assert expr.flavour == "windows"
    routes = {
        "render": wend_outcome(lambda: expr.render(env)),
        "compile": wend_outcome(lambda: expr.compile().render(env)),
        "bind": wend_outcome(lambda: expr.bind(env).render()),
    }
    for route, got in routes.items():
        if ref[0] == "ok":
            assert got == ("ok", str(ref[1])), (route, expr, env, got, ref[1])
        if elimination_free(term, WINDOWS):
            assert (got[0] == "ok") == (ref[0] == "ok"), (route, expr, env, got, ref)
        assert got[0] != "missing"
    assert routes["render"] == routes["compile"] or routes["render"][0] != "ok"
    if ref[0] == "ok":
        for attr in ("name", "stem", "suffix"):
            text = getattr(expr, attr)
            assert text.render(env) == getattr(ref[1], attr), attr


# -- containment -------------------------------------------------------------------

SAFE = {"param": [ROOT, SEG, SUB, DROOT, DSEG]}
safe_terms = st.recursive(
    st.one_of(
        st.tuples(
            st.just("lit"), st.sampled_from(["a", "b.txt", "c\\d", ".", "", ".hid"])
        ),
        st.tuples(st.just("param"), st.sampled_from(SAFE["param"])),
        st.tuples(
            st.just("tpl"),
            st.sampled_from(
                [
                    x
                    for x in WIN_TEMPLATES
                    if not PureWindowsPath(x.strings[0]).anchor
                    and "a:b" not in x.strings[0]
                ]
            ),
        ),
    ),
    lambda kids: st.one_of(
        st.tuples(st.just("join"), kids, kids),
        st.tuples(st.just("parent"), kids),
        st.tuples(st.just("with_suffix"), kids, st.sampled_from(WIN_SUFFIXES)),
        st.tuples(st.just("with_name"), kids, st.sampled_from([*WIN_NAMES, W])),
        st.tuples(st.just("with_stem"), kids, st.sampled_from([*WIN_STEMS, W])),
        st.tuples(
            st.just("tfield"),
            st.sampled_from(["name", "stem", "suffix"]),
            kids,
            st.sampled_from(CONV_SPECS),
            st.sampled_from([("", ""), ("bk_", ""), ("", ".bak")]),
        ).map(lambda t: (t[0], t[1], t[2], t[3][0], t[3][1], t[4])),
    ),
    max_leaves=6,
)
bases = st.sampled_from(["C:\\base", "\\\\srv\\share\\base", "C:base", "base"])


@SETTINGS
@given(safe_terms, win_envs, bases, st.data())
@example(
    ("with_suffix", ("tpl", t"{W}.txt"), ""),
    {"w": ".. "},
    "C:\\base",
    None,
).via("a name only an operation makes unstorable (§16.3)")
def test_bindings_cannot_escape_a_literal_base(term, env, base, data):
    """§16.3: below a literal base no binding of an AUTO, Segment or SubPath
    parameter leads outside it, whatever operations the term applies, and whether
    its values are given at once or bound in two steps. Windows is asked too,
    where it is the host: it reads the path as it is written."""
    try:
        expr = P(base, flavour="windows") / build(term, "windows")
    except PathOperationError, TypeError, ValueError:
        return
    first = {}
    if data is not None:
        keys = sorted(env)
        first = {k: env[k] for k in keys if data.draw(st.booleans(), label=k)}
    for got in (
        wend_outcome(lambda: expr.render(env)),
        wend_outcome(lambda: expr.bind(first).render(env)),
    ):
        event(got[0])
        if got[0] != "ok":
            continue
        out = PureWindowsPath(got[1])
        assert out.is_relative_to(base), (expr, env, out)
        assert out.anchor == PureWindowsPath(base).anchor
        for made in out.relative_to(base).parts:
            assert _storable(made), (expr, env, out, made)
        if os.name == "nt" and out.is_absolute():
            assert os.path.abspath(got[1]) == got[1]


OUTER = {
    "parent": lambda e: e.parent,
    "with_suffix": lambda e: e.with_suffix(".x"),
    "with_name": lambda e: e.with_name("x"),
    "with_name bound": lambda e: e.with_name(W),
    "with_stem": lambda e: e.with_stem("x"),
    "with_stem bound": lambda e: e.with_stem(W),
    "sibling": lambda e: e.sibling("x"),
}


@SETTINGS
@given(safe_terms, st.sampled_from(sorted(OUTER)), win_envs, bases)
def test_an_operation_leaves_a_literal_base_only_from_the_base(term, op, env, base):
    """§8: as for POSIX expressions, only where the path is the base itself."""
    try:
        whole = P(base, flavour="windows") / build(term, "windows")
        expr = OUTER[op](whole)
    except PathOperationError, TypeError, ValueError:
        return
    got = wend_outcome(lambda: expr.render(env))
    if got[0] != "ok":
        return
    out = PureWindowsPath(got[1])
    assert ".." not in out.parts, (expr, env, out)
    if not out.is_relative_to(base):
        event("outside")
        assert PureWindowsPath(whole.render(env)) == PureWindowsPath(base)


@pytest.mark.parametrize("flavour", ["posix", "windows"])
def test_a_name_bound_to_dotdot_is_one_error_on_every_route(flavour):
    base = P("a", flavour=flavour) / SUB
    e, env = base.with_name(W), {"sub": "d", "w": ".."}
    for route in (
        lambda: e.render(env),
        lambda: e.compile().render(env),
        lambda: e.bind(env),
        lambda: e.bind(w="..").render(sub="d"),
    ):
        with pytest.raises(InvalidBindingError):
            route()
    s = base.with_stem(W)
    for route in (lambda: s.render(env), lambda: s.bind(env)):
        with pytest.raises(PathOperationError):
            route()


# -- storable names (§16.3) -----------------------------------------------------------


def _names():
    chars = [chr(i) for i in range(0x250)] + ["\u2028", "\ud800", "😀"]
    yield from chars
    for c in chars:
        yield from (f"a{c}", f"{c}a", f"a{c}b", f"nul{c}", f"com1{c}x")
    for stem in ("con", "CONIN$", "clock$", "com0", "com10", "LPT³", "aux", "prn"):
        for tail in ("", " ", ".", " .x", ".tar.gz", "x", "..", " x"):
            yield stem + tail
    yield from ("", "..", "...", ".. ", ". .", ".a", " a", "-", "a..b")


def test_three_accounts_of_a_storable_name_agree():
    """§16.3 as the reference reads it, wend's check, and Python's own list."""
    for n in _names():
        want = _storable(n)
        assert (name_problem(n) is None) == want, n
        if n not in ("", ".", "..") and not set(n) & set("/\\:"):
            assert ntpath.isreserved(n) == (not want), n


# -- anchors and joins, by example (§16.1, §16.2) ---------------------------------------


def win(x="."):
    return P(x, flavour="windows")


@pytest.mark.parametrize(
    "s", ["//srv", "\\\\srv\\", "//srv//x", "///a/b", "\\\\.\\COM1", "//?/C:", "//"]
)
def test_open_anchors_are_refused(s):
    """pathlib lets a name joined onto these become part of the anchor."""
    root = Param("root")
    with pytest.raises(PathOperationError, match="incomplete Windows anchor"):
        win(s)
    with pytest.raises(InvalidBindingError, match="incomplete Windows anchor"):
        (win(root) / "x").render(root=s)
    assert (win(root) / "x").match(s) is None


def test_why_open_anchors_are_refused():
    p = PureWindowsPath("//srv") / "seg"
    assert (p.name, p.drive) == ("", "\\\\srv\\seg")


@pytest.mark.parametrize("left", ["C:\\a", "C:a", "C:", "\\a", "//s/h/a", "a", ".."])
@pytest.mark.parametrize("bound", [False, True])
def test_every_anchor_joins_as_pathlib_joins_it(left, bound):
    """Statically, and through an AnyPath whose value is known only when bound."""
    for right in ["x", "\\x", "C:x", "c:x", "D:x", "D:\\x", "C:", "//t/u/x", "./x:y"]:
        want = str(PureWindowsPath(left) / right)
        r, any_ = Param("r"), AnyPath("p")
        assert (win(left) / right).render() == want
        assert (win(left) / any_).render(p=right) == want
        assert (win(r) / right).render(r=left) == want
        assert (win(r) / right / "z").render(r=left) == str(PureWindowsPath(want, "z"))


def test_a_parameter_below_a_drive_is_a_segment():
    """§16.1: ``C:`` is not empty, so what follows it is not at the head."""
    e = win("C:") / Param("x")
    assert e.render(x="a") == "C:a"
    with pytest.raises(InvalidBindingError):
        e.render(x="D:\\a")
    assert e.is_absolute() is False
    assert win("\\a").is_absolute() is False
    assert win("C:\\a").is_absolute() is win("//s/h").is_absolute() is True


def test_absolute_needs_a_drive_and_a_root():
    e = win(Absolute("a")) / "x"
    assert e.render(a="C:/d") == "C:\\d\\x"
    for s in ("\\d", "/d", "C:d", "d"):
        with pytest.raises(InvalidBindingError, match="absolute"):
            e.render(a=s)


@pytest.mark.parametrize("name", ["x.", "NUL", "a:b", "..", ".. ", "a?"])
def test_an_operation_makes_storable_names_only(name):
    x = Param("x")
    for e in (win("d/a.t"), win(x), win("d") / x, win("d") / T(t"{x}.t", flavour=_W)):
        with pytest.raises(PathOperationError):
            e.with_name(name)
    # Literal text is as pathlib reads it, as a literal ".." is on POSIX.
    assert (win("d") / f"./{name}").render() == f"d\\{name}"


_W = "windows"


def test_an_anchor_in_a_template_is_literal():
    x = Param("x")
    assert T(t"C:\\d\\{x}", flavour=_W).render(x="a") == "C:\\d\\a"
    assert T(t"//s/h/{x}", flavour=_W).render(x="a") == "\\\\s\\h\\a"
    for t in (t"//{x}/share", t"//s/h{x}", t"{x}:\\d"):
        with pytest.raises(PathOperationError):
            T(t, flavour=_W)


# -- the flavour itself (§16.5, §16.6) ---------------------------------------------------


def test_the_flavour_is_never_guessed():
    """What reads as a Windows path stays the POSIX path it was."""
    for s in ("C:/x", "C:x", "//server/share/x", "a\\b", "\\\\server\\share"):
        assert P(s).flavour == "posix"
        assert P(s).render() == str(PurePosixPath(s))
    assert P(PureWindowsPath("C:/x")).render() == "C:\\x"
    assert P(PureWindowsPath("C:/x")).parent.render() == "."  # one POSIX name
    with pytest.raises(ValueError, match="flavour"):
        P("a", flavour="nt")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="flavour"):
        T(t"a", flavour="Windows")  # type: ignore[arg-type]


def test_expressions_of_two_flavours_do_not_mix():
    x = Param("x")
    a, w = P("a") / x, win("a") / x
    for mix in (
        lambda: a / w,
        lambda: w / a,
        lambda: a.under(w),
        lambda: w.relative_to(a),
        lambda: a.is_relative_to(w),
        lambda: w.rebase(win("a"), P("b")),
        lambda: P(w, flavour="posix"),
        lambda: P(a, flavour="windows"),
        lambda: (win(Param("r")) / "x").bind(r=P("a")),
        lambda: (win(Param("r")) / "x").render(r=P("a")),
        lambda: (P(Param("r")) / "x").bind(r=win("a")),
        lambda: (P("a") / SubPath("s")).bind(s=win("a")),
        lambda: T(t"{P('a')}/x", flavour=_W),
        lambda: T(t"{win('a')}/x"),
    ):
        with pytest.raises(FlavourError):
            mix()
    assert a != w
    assert P("a") != win("a")
    assert P(w) is w


def test_text_of_a_windows_path_keeps_its_rules():
    x = Param("x")
    src = win("C:\\d") / T(t"{x}.txt", flavour=_W)
    for use in (
        lambda: P("o") / src.name,
        lambda: P("o/a").with_name(src.stem + ".json"),
        lambda: P("o/a.b").with_stem("n_" + src.stem),
        lambda: T(t"o/{src.stem}.json"),
        lambda: T(t"o/{src.stem:>9}.json"),
        lambda: (P("o") / Param("y")).bind(y=src.name),
        lambda: P("o") / (P("a") / x).name.bind(x=src.stem),
    ):
        with pytest.raises(FlavourError):
            use()
    assert (P("o") / src.bind(x="a").name).render() == "o/a.txt"  # no parameter left
    assert (win("o") / (src.stem + ".json")).render(x="a") == "o\\a.json"
    # POSIX text in a Windows path: the segment it makes follows Windows rules.
    out = win("o") / (P("i") / x).name
    assert out.render(x="a") == "o\\a"
    with pytest.raises(InvalidBindingError):
        out.render(x="a:b")
    with pytest.raises(InvalidBindingError):
        src.name.render(x="a\\b")


def test_raw_operands_take_the_flavour():
    x = Param("x")
    for e in (
        win("a") / "b\\c" / x,
        "a\\b" / win("c") / x,
        win("a") / T(t"b/c/{x}", flavour=_W),
        win("a") / t"b\\c/{x}",
        win("a/b/z").sibling("c") / x,
        win("a/q").cousin("..\\a\\b\\c") / x,
    ):
        assert e.flavour == "windows"
        assert e.render(x="k") == "a\\b\\c\\k"
    assert (x / win("a")).render(x="C:") == "C:a"


def test_case_is_kept_and_expressions_compare_as_spelled():
    assert win("Data") != win("data")
    assert win("C:/Data/x").relative_to("c:/DATA").render() == "x"
    assert (win("C:/Data") / Param("x")).relative_to("c:/data").render(x="Q") == "Q"
    assert win("C:/Data").is_relative_to("c:/DATA")


def test_repr_pickle_copy_and_caches_keep_the_flavour():
    x = Param("x")
    e = (win("C:/d") / x).tag(a=1)
    e.compile()
    assert repr(win("C:/d") / x) == "PathExpr('C:\\\\d\\\\{x}', flavour='windows')"
    for c in (pickle.loads(pickle.dumps(e)), copy.copy(e), copy.deepcopy(e)):
        assert c == e
        assert c.flavour == "windows"
        assert c.render(x="q") == "C:\\d\\q"
        assert c.tags == {"a": 1}
    for s in ("a/b", "C:/x"):  # one text, both flavours, in either order
        assert P(s).render() == s
        assert win(s).render() == s.replace("/", "\\")
        assert P(s).render() == s


def test_derivations_keep_the_flavour():
    x = Param("x")
    src = win("C:/in") / x / "a.txt"
    out = src.with_suffix(".csv").rebase(win("C:/in"), win("D:/out"))
    assert out.render(x="q") == "D:\\out\\q\\a.csv"
    assert src.base is not None
    assert src.base.flavour == src.rebase(win("E:")).flavour == "windows"
    assert src.base_rel == win("a.txt")


def test_defaults_are_checked_where_they_are_used():
    e = win("d") / Param("x", default="a:b")
    assert (P("d") / Param("x", default="a:b")).render() == "d/a:b"
    with pytest.raises(InvalidBindingError):
        e.render()
    with pytest.raises(InvalidBindingError):
        e.compile().render()
    assert (win(DROOT) / T(t"{DN:0{DW}d}", flavour=_W)).render() == "\\d\\r\\007"


# -- the host (§16.7) and what is refused (§16.8) ------------------------------------------


def test_resolve_never_makes_a_path_of_the_other_kind():
    x = Param("x")
    e = win("C:/d") / x
    assert e.resolve(x="a", cls=PureWindowsPath) == PureWindowsPath("C:/d/a")
    assert e.resolve(x="a", cls=str) == "C:\\d\\a"
    with pytest.raises(FlavourError):
        e.resolve(x="a", cls=PurePosixPath)
    if os.name == "nt":
        assert e.resolve(x="a") == e.compile()(x="a") == WindowsPath("C:/d/a")
    else:
        for cls in (Path, PosixPath, PurePath):
            with pytest.raises(FlavourError, match="POSIX rules"):
                e.resolve(x="a", cls=cls)
        with pytest.raises(FlavourError):
            e.compile()(x="a")
    assert (P("d") / x).resolve(x="a", cls=PureWindowsPath) == PureWindowsPath("d/a")


def test_a_compiled_set_may_hold_both_flavours():
    x = Param("x", default="k")
    fn = compile_many([P("a") / x, win("a") / x, win("a") / x / "b"])
    assert fn.render(x="q") == ("a/q", "a\\q", "a\\q\\b")
    assert fn.render() == ("a/k", "a\\k", "a\\k\\b")
    with pytest.raises(InvalidBindingError):
        fn.render(x="a:b")


def _refusals():
    x = Param("x")
    w = win("C:/d") / x
    yield "requires", lambda: w.requires(Exists)
    yield "ensures", lambda: w.ensures(File)
    yield "Under", lambda: P("a").requires(Under(w))
    yield "check", lambda: w.check(x="a")
    yield "confirm", lambda: w.confirm(x="a")
    yield "checked", lambda: w.checked(x="a")
    yield "confirmed", lambda: w.confirmed(x="a")
    yield "Step", lambda: Step({"out": w})
    yield "Step by name", lambda: Step(out=w)
    yield "union", lambda: w | w
    yield "union with POSIX", lambda: P("a") | w
    yield "union with str", lambda: "a" | w
    yield "U", lambda: U(w)
    yield "Query", lambda: Query(w)
    yield "where", lambda: w.where(lambda m: True)
    yield "difference", lambda: w - "a"
    yield "difference from POSIX", lambda: P("a") - w
    yield "intersection", lambda: w & "a"
    yield "Lens source", lambda: Lens(w, P("a") / x)
    yield "Lens target", lambda: Lens(P("a") / x, w)
    yield "relate", lambda: relate(w, w)
    yield "relate to POSIX", lambda: relate(P("a"), w)
    yield "relate thorough", lambda: relate(w, w, thorough=True)

    def entry():
        from wend.schema import Entry

        return Entry(w, "file")

    def tree():
        from wend.schema import Entry, Tree

        class Project(Tree):
            a = Entry("a", "file")

        return Project(win("C:/d")).a

    def graph():
        from wend.effects import EffectGraph

        return EffectGraph({"s": Step(out=w)})

    def path_of():
        from wend.pydantic import PathOf

        return PathOf(w)

    def to_polars():
        from wend.frame import to_polars

        return to_polars(w)

    def resolve_frame():
        import polars as pl

        from wend.frame import resolve_frame

        return resolve_frame(w, pl.DataFrame({"x": ["a"]}))

    def under_layout():
        from wend.infer import infer

        return infer(["a/1.txt", "a/2.txt"]).layouts[0].under(w)

    for f in (
        entry,
        tree,
        graph,
        path_of,
        to_polars,
        resolve_frame,
        under_layout,
    ):
        yield f.__name__, f


@pytest.mark.parametrize("use", [pytest.param(f, id=name) for name, f in _refusals()])
def test_what_has_only_posix_rules_refuses_windows(use):
    """§16.8: a wrong answer is not given where a right one is not defined."""
    with pytest.raises(FlavourError):
        use()


def test_template_values_keep_the_rules():
    """Interpolated constants are formatted segments, or paths, as in §4."""
    assert T(t"a/{'b\\c'}", flavour=_W).render() == "a\\b\\c"  # a path operand
    for value in ("b\\c", "nul", "x:y", ".. "):
        with pytest.raises(PathOperationError):
            T(Template("a/", Interpolation(value, "v", "s", "")), flavour=_W)
    assert W.name == "w"
