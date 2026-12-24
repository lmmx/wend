"""Adversarial inputs: traversal, absolute paths, hostile values (symlinks: fs_test.py)."""

from pathlib import Path, PurePosixPath

import pytest

from wend import (
    ContainmentError,
    InvalidBindingError,
    P,
    Param,
    PathOperationError,
    SubPath,
    T,
    Under,
)


BASE = P("/srv/static")
TRAVERSALS = [
    "..",
    "../x",
    "../../etc/passwd",
    "a/../../b",
    "/etc/passwd",
    "//net/share",
    "a/b",
]


@pytest.mark.parametrize("value", TRAVERSALS + ["", ".", "x\x00y"])
def test_segment_parameters_cannot_escape(value):
    with pytest.raises(InvalidBindingError):
        (BASE / Param("name")).render(name=value)
    with pytest.raises(InvalidBindingError):
        (BASE / Param("name")).render(
            name=PurePosixPath(value) if "\x00" not in value else value
        )


@pytest.mark.parametrize("value", ["..", "../x", "a/../b", "/etc", "//x"])
def test_subpaths_cannot_escape(value):
    with pytest.raises(InvalidBindingError):
        (BASE / SubPath("rel")).render(rel=value)


def test_subpaths_are_canonicalised():
    e = BASE / SubPath("rel") / "f"
    assert e.render(rel="a/./b") == e.render(rel="a//b/") == "/srv/static/a/b/f"


@pytest.mark.parametrize("value", ["../x", "a/b", "/x"])
def test_formatted_fields_cannot_inject_separators(value):
    with pytest.raises(InvalidBindingError):
        (BASE / T(t"{Param('w')}.csv")).render(w=value)


@pytest.mark.parametrize("value", ["..", ".", ""])
def test_formatted_segments_cannot_become_dot_segments(value):
    with pytest.raises(InvalidBindingError):
        (BASE / T(t"{Param('w'):s}")).render(w=value)


def test_non_path_values_are_rejected_for_path_positions():
    for value in [5, b"bytes", None, ["a"]]:
        with pytest.raises(InvalidBindingError):
            (Param("root") / "x").render(root=value)
        with pytest.raises(InvalidBindingError):
            (BASE / SubPath("rel")).render(rel=value)


def test_operations_before_a_join_do_not_reopen_traversal():
    # The parameter heads its own expression, then moves below BASE.
    asset = BASE / P(Param("name")).with_suffix(".png")
    assert asset.render(name="logo") == "/srv/static/logo.png"
    for value in ["../../etc/passwd", "/etc/passwd", "a/b"]:
        with pytest.raises(InvalidBindingError):
            asset.render(name=value)
    assert (BASE / T(t"{Param('name')}").with_suffix(".png")).render(name="x") == (
        "/srv/static/x.png"
    )


def test_segments_format_other_values_like_fstrings():
    for value, text in [(5, "5"), (-1, "-1"), (None, "None"), (1.5, "1.5")]:
        assert (BASE / Param("name")).render(name=value) == f"/srv/static/{text}"
    with pytest.raises(InvalidBindingError):
        (BASE / Param("name")).render(name=b"bytes")


def test_literal_strings_are_trusted_paths():
    # Documented: safety applies to parameter bindings. A str joined directly
    # is a literal path with pathlib semantics, so untrusted input must be
    # bound to a Param rather than joined.
    assert (BASE / "../../etc/passwd").render() == str(
        Path("/srv/static") / "../../etc/passwd"
    )
    assert (BASE / "/etc/passwd").render() == "/etc/passwd"


def test_head_parameters_are_trusted_roots():
    assert (Param("root") / "x").render(root="../up") == "../up/x"


# Names and stems given to a name only a binding knows (SEMANTICS.md §5, §8).
DOTTED = [
    (lambda: (P("a") / Param("p")).with_stem(Param("s")), {"p": "a.", "s": "."}),
    (lambda: (P("a") / Param("p")).with_stem(Param("s")), {"p": "a", "s": ".."}),
    (lambda: (P("a") / Param("p")).with_stem("."), {"p": "a."}),
    (lambda: (P("a") / Param("p")).with_stem(".."), {"p": "a"}),
    (lambda: P("a/b").with_stem(Param("s")), {"s": ".."}),
    (lambda: P("a/b.").with_stem(Param("s")), {"s": "."}),
    (lambda: (P("a") / SubPath("p")).with_stem(".."), {"p": "x/y"}),
    (lambda: (P("a") / SubPath("p")).with_name(Param("s")), {"p": "x", "s": ".."}),
    (lambda: (P("a") / Param("p")).with_name(Param("s")), {"p": "x", "s": ".."}),
]


@pytest.mark.parametrize("make, env", DOTTED)
def test_no_binding_names_a_path_dotdot(make, env):
    for e in (make(), make() / "etc", P(Param("root")) / make()):
        full = {"root": "r", **env}
        for attempt in (
            lambda e=e: e.render(full),
            lambda e=e: e.compile()(full),
            lambda e=e: e.bind(full),
            lambda e=e: e.bind({k: full[k] for k in list(env)[:1]}).render(full),
            lambda e=e: e.bind({k: full[k] for k in list(env)[1:]}).render(full),
        ):
            with pytest.raises((InvalidBindingError, PathOperationError)):
                attempt()


def test_a_name_the_program_writes_may_be_dotdot():
    # Literal text is trusted, as a literal ".." segment is (§4).
    assert (P("a") / Param("p")).with_name("..").render(p="x") == "a/.."
    below = (P("a") / SubPath("p")).with_name("..")
    assert below.render(p="x/y") == below.bind(p="x/y").render() == "a/x/.."
    # A stem is part of a name: none makes the whole of it "..".
    for make in (
        lambda: P("a/b").with_stem(".."),
        lambda: P("a/b.").with_stem("."),
        lambda: (P(Param("root")) / "b").with_stem(".."),
    ):
        with pytest.raises(PathOperationError):
            make()
    assert (P("a") / Param("p")).with_stem("..").render(p="x.csv") == "a/...csv"


def test_an_empty_subpath_leaves_the_base_to_the_operation():
    # As in pathlib. Under refuses it (SEMANTICS.md §8).
    e = P("/srv/static") / SubPath("d")
    for made, want in (
        (e.parent, "/srv"),
        (e.with_name(Param("s")), "/srv/secrets"),
        (e.with_stem(Param("s")), "/srv/secrets"),
        (e.with_suffix(".x"), "/srv/static.x"),
    ):
        env = {k: v for k, v in {"d": "", "s": "secrets"}.items() if k in made.params}
        assert made.render(env) == want
        with pytest.raises(ContainmentError):
            made.requires(Under("/srv/static")).render(env)
