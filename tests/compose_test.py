"""wend._experimental.compose against wend._experimental.small_world: what a
summary claims of a nested, parameterised pipeline before any binding, and
what every interleaving does in small worlds."""

import sys
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    SubPath,
    T,
    Writable,
)
from wend._experimental import small_world as sw
from wend._experimental.compose import (
    Bound,
    Each,
    Index,
    Par,
    Seq,
    WideningError,
    fuse,
    par,
    relax,
    summarise,
)
from wend.effects import EffectGraph
from wend.errors import WendError


sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))
import compose_corpus as corpus  # noqa: E402


x, y, k, j = (Param(n) for n in "xykj")
n = Param("n", type=int)
R, D = P("r"), P("r") / "d"
FAMILIES = {
    "r": R,
    "d": D,
    "d_x": D / x,
    "d_y": D / T(t"{y}"),
    "x": R / x,
    "d_x_z": D / x / "z",
    "d_rel": D / SubPath("rel"),
    "d_xt": D / T(t"{x}.t"),
    "d_xu": (D / T(t"{x}.t")).with_suffix(".u"),
    "d_k": D / k,
    "d_kt": D / T(t"{k}.t"),
    "d_ku": (D / T(t"{k}.t")).with_suffix(".u"),
    "k_x": R / k / x,
    "k_j": R / k / j,
    "kj": D / T(t"{k}_{j}"),
    "k_n": D / T(t"{k}_{n:02d}"),
    "k-n": D / T(t"{k}-{n:02d}"),
    "n_n": D / T(t"{n:02d}"),
    "k_head": P(k) / "d",
}
ROLES = {
    "read": ((File, Exists, Readable), ()),
    "peek": ((Readable,), ()),
    "list": ((Dir, Exists, Listable), ()),
    "create": ((Absent, Creatable), (File, Exists)),
    "make": ((), (Exists,)),
    "write": ((Writable,), ()),
    "rewrite": ((File, Exists, Writable), (File, Exists)),
    "mkdir": ((Absent, Creatable), (Dir, Exists)),
    "delete": ((Exists,), (Absent,)),
    "scrub": ((Writable,), (Absent,)),
    "watch": ((Exists,), ()),
    "watchdir": ((Dir, Exists), ()),
    "absent": ((Absent,), ()),
    "unknown": ((), ()),
}
INDEXES = [
    Index("I", k),
    Index("J", k, j, nonempty=True),
    Index("N", k, n),
    Index("O", j, nonempty=True),
]
TEXTS = ["a", "b", "a.t", "a_b", "b_a", "a-", ".t", "", "r"]
INTS = [1, 2, -1, -10, 10]
ANY = {"x": TEXTS, "y": TEXTS, "k": TEXTS, "j": TEXTS, "n": INTS}
ANY["rel"] = [".", "a", "a/z", "b"]
VALUES = [
    {"x": "a"},
    {"x": y},
    {"x": k},
    {"x": T(t"{y}.t").name},
    {"x": y, "y": x},
    {"k": x},
    {"y": Param("k"), "rel": SubPath("rel2")},
]
ANY["rel2"] = ANY["rel"]


def port(role, family):
    pre, post = ROLES[role]
    e = FAMILIES[family]
    e = e.requires(*pre) if pre else e
    return e.ensures(*post) if post else e


def step(role, expr):
    pre, post = ROLES[role]
    expr = expr.requires(*pre) if pre else expr
    return Step(p=expr.ensures(*post) if post else expr)


steps = st.lists(
    st.tuples(st.sampled_from(sorted(ROLES)), st.sampled_from(sorted(FAMILIES))),
    min_size=1,
    max_size=2,
    unique_by=lambda t: t[1],
).map(lambda ps: Step({f"p{i}": port(*p) for i, p in enumerate(ps)}))


# Roles in an order that hands one path on, so that needs are met inside.
CHAINS = [
    ["create", "read", "delete"],
    ["create", "delete", "create"],
    ["make", "watch", "read"],
    ["mkdir", "list", "delete"],
    ["create", "rewrite", "read"],
    ["delete", "absent", "create"],
    ["mkdir", "watchdir"],
]
INSIDE = {"d": ["d_x", "d_k", "d_kt", "kj", "n_n"], "r": ["d", "x", "k_x", "k_j"]}


@st.composite
def chains(draw, taken):
    """A Seq whose steps hand one path on, or fill a directory made first."""
    if draw(st.booleans()):
        family = draw(st.sampled_from(sorted(FAMILIES)))
        roles = draw(st.sampled_from(CHAINS))
        parts = [Step(p=port(r, family)) for r in roles]
    else:
        outer = draw(st.sampled_from(sorted(INSIDE)))
        inner = draw(st.sampled_from(INSIDE[outer]))
        parts = [
            Step(p=port(draw(st.sampled_from(["mkdir", "watchdir"])), outer)),
            Step(p=port(draw(st.sampled_from(["create", "write"])), inner)),
            Step(p=port(draw(st.sampled_from(["list", "watch", "delete"])), outer)),
        ]
    free = [i for i in INDEXES if i.name not in taken]
    parts = [
        Each(draw(st.sampled_from(free)), p) if draw(st.integers(0, 3)) == 0 else p
        for p in parts
    ]
    return Seq({f"c{i}": p for i, p in enumerate(parts)})


@st.composite
def blocks(draw, depth=2, taken=frozenset()):
    kind = draw(st.sampled_from(["step", "seq", "par", "each", "bind", "chain"]))
    if kind == "chain":
        return draw(chains(taken))
    if depth == 0 or kind == "step":
        return draw(steps)
    if kind in ("seq", "par"):
        size = draw(st.integers(2, 3 if kind == "seq" else 2))
        parts = [draw(blocks(depth - 1, taken)) for _ in range(size)]
        return (Seq if kind == "seq" else Par)(
            {f"s{i}": b for i, b in enumerate(parts)}
        )
    if kind == "each":
        free = [i for i in INDEXES if i.name not in taken]
        index = draw(st.sampled_from(free))
        return Each(index, draw(blocks(depth - 1, taken | {index.name})))
    return Bound(draw(blocks(depth - 1, taken)), draw(st.sampled_from(VALUES)))


@st.composite
def worlds(draw):
    env = {name: draw(st.sampled_from(pool)) for name, pool in ANY.items()}
    keysets = {}
    for i in INDEXES:
        keys = st.tuples(*(st.sampled_from(ANY[p]) for p in i.params))
        keysets[i.name] = draw(
            st.lists(keys, min_size=int(i.nonempty), max_size=2, unique=True)
        )
    return env, keysets


# A value for each name, and no key for any index.
ONE = (dict.fromkeys(ANY, "a") | {"n": 1}, {i.name: [] for i in INDEXES})


SMALL = settings(
    max_examples=400, deadline=None, suppress_health_check=list(HealthCheck)
)
STATES = 6_000
EVIDENCE = defaultdict(Counter)


def tags(block, env, keysets):
    return frozenset(i.tag for i in sw.instances(block, env, keysets)[1])


def summary_of(block, **options):
    try:
        return summarise(block, **options)
    except WendError:
        return None  # a substitution no binding of the parameter allows


def tight(data, block, env, keysets):
    """Some of the steps, to be stingy."""
    names = sorted(tags(block, env, keysets))
    return frozenset(
        data.draw(st.sets(st.sampled_from(names)) if names else st.just(set()))
    )


def audited(claim, block, s, world, **options):
    options = {"trees": 12, "limit": STATES, **options}
    EVIDENCE[claim].update(sw.audit(block, s, *world, **options))


@SMALL
@given(block=blocks(), world=worlds(), filled=st.booleans(), data=st.data())
def test_every_claim_holds_in_every_interleaving(block, world, filled, data):
    s = summary_of(block)
    if s is None:
        return
    if s.conditions:
        s = s.given(*s.conditions)
        assert s.deterministic
    stingy = [tight(data, block, *world)]
    audited("every claim", block, s, world, stingy=stingy, fill=[filled])


@SMALL
@given(block=blocks(), world=worlds())
def test_open_parents_never_clash_where_every_step_leaves_them_open(block, world):
    s = summary_of(block, open_parents=True)
    if s is not None:
        audited("open parents", block, s, world)


@SMALL
@given(block=blocks(), values=st.sampled_from(VALUES), world=worlds(), data=st.data())
def test_a_bound_summary_holds_of_the_instance(block, values, world, data):
    # The summary is made once, before the substitution; the evaluator runs
    # the instance.
    s = summary_of(block)
    if s is None:
        return
    try:
        s = s.bind(values)
    except WendError:
        return
    if s.conditions:
        s = s.given(*s.conditions)
    instance = Bound(block, values)
    stingy = [tight(data, block, *world)]
    audited("bind", instance, s, world, stingy=stingy)


HANDED = ["create", "read", "delete", "rewrite", "peek", "make", "watch", "mkdir"]


@st.composite
def handed(draw, families=("d_x", "d_y", "x", "d_xt", "d_k", "d_x_z")):
    """Steps that each use one path of a few, as an earlier one may leave it."""
    size = draw(st.integers(2, 4))
    return [
        Step(p=port(draw(st.sampled_from(HANDED)), draw(st.sampled_from(families))))
        for _ in range(size)
    ]


@SMALL
@given(
    parts=st.one_of(st.lists(blocks(depth=1), min_size=2, max_size=4), handed()),
    world=worlds(),
    known=st.booleans(),
    data=st.data(),
)
def test_the_layers_of_a_seq_complete_as_it_does(parts, world, known, data):
    env, keysets = world
    block = Seq({f"s{i}": b for i, b in enumerate(parts)})
    given_ = [D] if known else []
    try:
        layers = relax(block, given=given_)
    except WendError:
        return
    if len(layers) == len(parts):
        return
    layered = Seq(
        {f"@{i}": Par({m: block.parts[m] for m in ms}) for i, ms in enumerate(layers)}
    )
    EVIDENCE["relax"].update(
        sw.audit_same_completions(
            block,
            layered,
            env,
            keysets,
            given=[sw.path_of(e, env) for e in given_],
            trees=12,
            stingy=[tight(data, block, env, keysets)],
            limit=STATES,
        )
    )


@SMALL
@given(
    index=st.sampled_from(INDEXES),
    pair=st.one_of(
        st.tuples(steps, steps),
        handed(("d_k", "d_kt", "k_j", "kj", "k_n", "n_n")).map(lambda ps: ps[:2]),
    ),
    world=worlds(),
    data=st.data(),
)
def test_two_fused_eaches_complete_as_one_after_the_other(index, pair, world, data):
    first, second = pair
    env, keysets = world
    given_ = [R, D]
    apart = Seq(first=Each(index, first), second=Each(index, second))
    if fuse(apart.parts["first"], apart.parts["second"], given=given_):
        return
    EVIDENCE["fuse"].update(
        sw.audit_same_completions(
            apart,
            Each(index, Seq(first=first, second=second)),
            env,
            keysets,
            given=[sw.path_of(e, env) for e in given_],
            trees=12,
            stingy=[tight(data, apart, env, keysets)],
            limit=STATES,
        )
    )


SETTLED = ("discharged", "refuted")


def verdicts(s):
    return {(m.where, m.port, m.atom): m.status for m in s.needs}


flat = st.lists(steps, min_size=2, max_size=5)


@SMALL
@given(parts=flat)
def test_a_seq_of_steps_knows_all_the_flat_graph_knows(parts):
    # The two share no composition: the graph walks a schedule.
    named = {f"s{i}": b for i, b in enumerate(parts)}
    ours = verdicts(summarise(Seq(named)))
    graph = EffectGraph(named, builtin_values=True)
    for o in graph.obligations(list(named)):
        if o.status in ("discharged", "refuted"):
            mine = ours[o.port.step, o.port.name, o.atom]
            EVIDENCE["flat"][o.status, mine] += 1
            # Facts that contradict each other are of no run: either answer.
            assert mine in SETTLED, o


@SMALL
@given(a=steps, b=steps, world=worlds())
@example(
    a=step("rewrite", FAMILIES["d_xu"]), b=step("make", FAMILIES["d_x_z"]), world=ONE
)
def test_a_par_without_clashes_is_independent_in_the_flat_graph(a, b, world):
    s = summarise(Par(a=a, b=b))
    graph = EffectGraph({"a": a, "b": b}, builtin_values=True)
    if s.deterministic:
        EVIDENCE["par"]["no clash"] += 1
        if not graph.independent("a", "b"):
            # Where the graph cannot name the directory the two share, it does
            # not ask whether one requires something inside it. The summary
            # asks of one at or below it, and the small worlds decide.
            assert not graph.dependencies()["a"] | graph.dependencies()["b"]
            assert {(c.via, c.parent) for c in graph.conflicts} == {("parent", None)}
            stingy = [frozenset(), frozenset({"a"}), frozenset({"b"})]
            audited("par", Par(a=a, b=b), s, world, stingy=stingy)
    elif graph.independent("a", "b"):
        # Kept apart here alone: a missing directory both may make matters
        # though neither checks that it may create its path.
        EVIDENCE["par"]["parents alone"] += 1
        assert {c.via for c in s.clashes} == {"parent"}


@SMALL
@given(parts=st.lists(blocks(depth=1), min_size=3, max_size=4), data=st.data())
def test_how_a_seq_is_bracketed_changes_no_answer(parts, data):
    named = {f"s{i}": b for i, b in enumerate(parts)}
    whole = summary_of(Seq(named))
    if whole is None:
        return
    cut = data.draw(st.integers(1, len(parts) - 1))
    items = list(named.items())
    nested = summarise(
        Seq({"@l": Seq(dict(items[:cut])), "@r": Seq(dict(items[cut:]))})
    )

    def plainly(s):
        return {
            (w.split("/", 1)[1] if w[:1] == "@" else w, p, a): v in SETTLED or v
            for (w, p, a), v in verdicts(s).items()
        }

    assert plainly(nested) == plainly(whole)
    assert len(nested.clashes) == len(whole.clashes)
    EVIDENCE["brackets"]["seqs"] += 1


# -- two keys that differ render apart -------------------------------------------------

LIT = ["", "_", "-", "x", "1", ".", "a"]
CHOSEN = Param("k", choices={"a", "b", "a_b"})
FIELDS = [T(t"{k}"), T(t"{j}"), T(t"{n:02d}"), T(t"{n:d}"), T(t"{n:3d}"), T(t"{n}")]
FIELDS += [T(t"{CHOSEN}"), T(t"{x}"), T(t"{k!r}"), T(t"{n:x}"), T(t"{k:>3}")]
KEYS = {
    "k": [*TEXTS, "1", "1_1", "-1", "x", 1, True, 1.0],
    "j": ["a", "b", "b_a", "_", "1", "-1", "-", "x"],
    "n": [0, 1, 2, -1, -10, 10, 100, True, False],
}


@settings(SMALL, max_examples=600)
@given(
    fields=st.lists(st.sampled_from(FIELDS), min_size=1, max_size=3),
    literals=st.lists(st.sampled_from(LIT), min_size=4, max_size=4),
    cut=st.integers(0, 3),
    keys=st.sets(st.sampled_from("kjn"), min_size=1, max_size=2),
    seed=st.randoms(use_true_random=False),
)
def test_keys_told_apart_never_render_one_path(fields, literals, cut, keys, seed):
    pieces = [P("r")]
    try:
        text = T(t"{literals[0]:}").name if literals[0] else None
        segments = [text] if text is not None else []
        for i, f in enumerate(fields):
            if i == cut and segments:
                pieces.append(P(joined(segments)))
                segments = []
            segments.append(f.name)
            if literals[i + 1]:
                segments.append(literals[i + 1])
        pieces.append(P(joined(segments)))
        e = pieces[0]
        for more in pieces[1:]:
            e = e / more
    except WendError:
        return
    keys = sorted(keys & e.param_names)
    if not keys:
        return
    index = Index("Q", *keys)
    block = Each(index, Step(o=e.requires(Writable)))
    told = not [c for c in summarise(block).clashes if c.via == "path"]
    EVIDENCE["keys"][told] += 1
    if not told:
        return
    pool = [{p: seed.choice(KEYS[p]) for p in {"k", "j", "n"}} for _ in range(60)]
    for one in pool:
        for two in pool:
            two = {**two, **{p: one[p] for p in {"k", "j", "n"} - {*keys}}}
            if all(one[p] == two[p] or str(one[p]) == str(two[p]) for p in keys):
                continue
            a = sw.path_of(e, {**one, "x": "a"})
            b = sw.path_of(e, {**two, "x": "a"})
            if a is not None and b is not None:
                EVIDENCE["keys"]["pairs"] += 1
                m = min(len(a), len(b))
                assert a[:m] != b[:m], (e.pattern, one, two, a)


def joined(texts):
    out = texts[0]
    for more in texts[1:]:
        out = out + more
    return out if not isinstance(out, str) else P(out).name


# -- by hand: what each rule is for, and what each side condition stops ---------------

KEY = Index("I", k)
FULL = Index("F", k, nonempty=True)
TWO = {"I": [("a",), ("b",)], "F": [("a",), ("b",)], "J": [("a", "a"), ("a", "b")]}


def said(s, where, atom="exists"):
    return verdicts(s)[where, "p", atom]


def check(block, s, env=None, keysets=TWO, **options):
    return sw.audit(block, s, env or {}, keysets, **options)


def test_what_a_block_no_longer_needs_it_still_touches():
    # The scratch file is made and removed inside, so nothing outside provides
    # it; two such blocks clash over it all the same.
    job = Seq(
        make=step("create", D / "tmp"),
        use=step("read", D / "tmp"),
        drop=step("delete", D / "tmp"),
    )
    alone = summarise(job, given=[D])
    assert said(alone, "use") == said(alone, "drop") == "discharged"
    assert alone.deterministic
    both = Par(one=job, two=job)
    s = summarise(both, given=[D])
    assert not s.deterministic and s.conditions is None
    assert said(s, "one/use") == "at risk"
    assert check(both, s, trees=4)["races"]


def test_each_key_goes_its_own_way_only_where_the_path_tells_keys_apart():
    apart = [D / k / "x", D / T(t"{k}.csv"), R / k / j, D / T(t"{n:03d}") / k]
    assert all(
        summarise(Each(Index("Q", *e.param_names), step("create", e))).conditions
        for e in apart
    )
    # A key at the head may be a path inside another's; a changed suffix and
    # two texts side by side may render one name for two keys.
    not_apart = [
        P(k) / "d",
        (D / T(t"{k}.t")).with_suffix(".u"),
        D / T(t"{k}_{j}"),
        D / "one",
        D / T(t"{k!r}"),
    ]
    for e in not_apart:
        index = Index("Q", *(e.param_names or {"k"}))
        s = summarise(Each(index, step("create", e)))
        assert s.conditions is None, e.pattern
    assert (
        summarise(Each(KEY, step("create", D / k)), builtin_values=False).conditions
        is None
    )


@pytest.mark.parametrize(
    "e, keys",
    [
        ((D / T(t"{k}.t")).with_suffix(".u"), [("",), (".t",)]),
        (D / T(t"{k}_{j}"), [("a", "b_a"), ("a_b", "a")]),
        (D / T(t"{k}-{n:02d}"), [("a", -10), ("a-", 10)]),
        (P(k) / "d", [("r",), ("r/d",)]),
    ],
    ids=["suffix", "two texts", "a sign", "a head"],
)
def test_keys_that_differ_do_collide_where_the_summary_says_they_may(e, keys):
    index = Index("Q", *(q for q in "kjn" if q in e.param_names))
    block = Each(index, step("create", e))
    assert check(block, summarise(block), keysets={"Q": keys})["races"]


def test_a_number_beside_a_text_is_read_off_from_its_own_end():
    chosen = Param("k", choices={"a", "b"})
    for e, told in [
        (T(t"{k}_{n:02d}"), True),  # what follows the last _ is the number
        (T(t"{n:02d}-{k}"), True),  # what precedes the first - that is no sign
        (T(t"{k}-{n:02d}"), False),  # a- and 10, or a and -10
        (T(t"{chosen}-{n:02d}"), True),
        (T(t"{k}{n:02d}"), False),
        (T(t"{n:02d}_{j}_{k}"), False),
        (T(t"{n:02d}_{k}"), True),
        (T(t"{n:3d}"), True),
        (T(t"{n:x}"), False),  # true, but not a rule here
    ]:
        index = Index("Q", *(q for q in "kjn" if q in P(e).param_names))
        s = summarise(Each(index, step("create", D / e)))
        assert (s.conditions is not None) == told, P(e).pattern


def test_an_empty_each_establishes_nothing():
    fill, look = step("make", D / k / "x"), step("watch", D)
    for index, status in ((KEY, "entry"), (FULL, "discharged")):
        s = summarise(Seq(fill=Each(index, fill), look=look))
        assert said(s, "look") == status
        # Within the same keys there is one to have run.
        s = summarise(
            Seq(fill=Each(index, fill), look=Each(index, step("watch", D / k)))
        )
        assert said(s, "look") == "discharged"
    s = summarise(Seq(fill=Each(KEY, fill), look=look))
    empty = {"I": [], "F": []}
    asked = s.given(D / Param(KEY.key("k")))
    assert said(asked, "look") == "entry"  # what is given for no key, too
    check(Seq(fill=Each(KEY, fill), look=look), asked, keysets=empty)


def test_what_is_given_of_every_key_must_render_for_every_key():
    # The key "" names no directory, so it is not so that every key's exists,
    # and `r` need not.
    over = Index("J", k, nonempty=True)
    b = Seq(a=step("watch", R), b=Each(over, step("make", D / k)))
    s = summarise(b).given(D / Param(over.key("k")))
    assert said(s, "a") == "discharged"
    assert check(b, s, keysets={"J": [("a",)]})["discharged"]
    assert not check(b, s, keysets={"J": [("a",), ("",)]})["starts"]


def test_a_substitution_may_not_widen_what_a_proof_rests_on():
    # Apart only because k is one of two names.
    one = Param("k", choices={"a", "b"})
    block = Par(o=step("create", D / one), p=step("create", D / "c"))
    s = summarise(block)
    assert s.conditions
    free = {"k": Param("other")}
    with pytest.raises(WideningError):
        s.bind(free)
    assert summarise(Bound(block, free)).conditions is None
    assert s.bind(k="a").conditions
    assert s.bind(k=Param("other", choices={"a"})).conditions
    for p, v in (
        (SubPath("k"), P("..") / "x"),
        (SubPath("k"), P("a")),
        (Param("k", type=int), Param("m")),
        (Param("k", type=int), T(t"{x}").name),
        (Param("k", choices={"a"}), P("a")),
    ):
        s = summarise(step("watch", D / p))
        if v == P("a") and p.choices is None:
            assert s.bind(k=v).needs[0].expr.pattern == "r/d/a"
        else:
            with pytest.raises(WideningError):
                s.bind(k=v)


def test_a_substitution_neither_captures_a_key_nor_is_captured():
    inner = Each(KEY, step("create", D / k / x))
    s = summarise(Each(Index("O", k), Bound(inner, {"x": k})))
    assert s.uses[0].expr.pattern == "r/d/{k∈I}/{k∈O}"
    block = Bound(inner, {"x": k, "k": y})
    s = summarise(block)
    assert s.uses[0].expr.pattern == "r/d/{k∈I}/{k}"
    check(block, s, {"k": "a", "y": "b"})
    with pytest.raises(ValueError, match="inside another"):
        summarise(Each(KEY, inner))


def test_a_directory_made_first_removes_the_clash_of_those_who_fill_it():
    fill = Each(KEY, step("create", D / k))
    assert [e.pattern for e in summarise(fill).conditions] == ["r/d"]
    made = Seq(open=step("mkdir", D), fill=fill, look=step("list", D))
    s = summarise(made)
    assert s.deterministic and [c.cleared for c in s.all_clashes] == [True]
    assert said(s, "look") == said(s, "look", "dir") == "discharged"
    check(made, s, stingy=[frozenset(), frozenset(["fill"])])
    # Not if a sibling may remove it, nor if it is removed before.
    beside = Par(it=made, drop=step("delete", D))
    assert not all(c.cleared for c in summarise(beside).all_clashes)
    gone = Seq(open=step("mkdir", D), drop=step("delete", D), fill=fill)
    assert summarise(gone).conditions is None
    assert summarise(gone, given=[D]).conditions is None


def test_a_missing_parent_matters_to_all_who_may_make_it():
    # Neither checks that it may create, and one's effect is not known: with
    # one's directories closed to the other, who is first decides.
    for role in ("make", "absent"):
        block = Par(a=step("make", D / "a"), b=step(role, D / "b"))
        s = summarise(block)
        assert [c.via for c in s.clashes] == ["parent"]
        assert check(block, s, stingy=[frozenset(), frozenset({"a"})])["races"]
        assert summarise(block, given=[D]).deterministic
        assert summarise(block, open_parents=True).deterministic == (role == "make")


def test_a_sibling_may_undo_what_removed_a_clash():
    fill = Par(a=step("make", D / "a"), b=step("make", D / "b"))
    made = Seq(first=step("mkdir", D), then=fill)
    assert summarise(made).deterministic
    s = summarise(Par(l=made, r=step("delete", D)))
    assert [c for c in s.clashes if c.via == "parent"] and s.conditions is None
    check(Par(l=made, r=step("delete", D)), s)


def test_what_a_fact_implied_may_outlast_it():
    a, b, c = step("create", D / "a"), step("delete", D / "a"), step("list", D)
    for block in (
        Seq(a=a, b=b, c=c),
        Seq({"@": Seq(a=a, b=b), "c": c}),
        Seq({"a": a, "@": Seq(b=b, c=c)}),
    ):
        s = summarise(block)
        assert s.with_status("discharged")[-1].where.endswith("c")
        check(block, s)


def test_what_came_first_does_not_outlast_a_change_inside_the_block():
    # The later block is analysed first, alone; what is then found to run before
    # it may not reach the step.
    later = Seq(b=step("unknown", D), c=step("watch", D))
    b = Seq(a=step("make", D), then=later)
    s = summarise(b)
    assert said(s, "then/c") == "at risk"
    check(b, s)


def test_what_a_fact_implied_ends_with_a_later_change_or_a_sibling():
    # Making and deleting `r/d/x` leaves `r/d`, until something deletes that.
    there_and_gone = {"a": step("make", D / x), "b": step("delete", D / x)}
    gone = Seq(**there_and_gone, c=step("delete", D), d=step("watch", D))
    beside = Seq(a=Par(l=Seq(there_and_gone), r=step("delete", D)), d=step("watch", D))
    apart = Seq(
        a=Par(l=Seq(there_and_gone), r=step("make", R / "e")), d=step("watch", D)
    )
    for block, status in (
        (gone, "refuted"),
        (beside, "at risk"),
        (apart, "discharged"),
    ):
        s = summarise(block)
        assert said(s, "d") == status
        found = check(block, s, {"x": "a"}, trees=60)
        assert found["completed" if status == "at risk" else status]


def test_what_exists_at_the_start_is_given_once():
    with pytest.raises(ValueError, match="outermost"):
        par({"a": summarise(step("watch", D), given=[D])})


@pytest.mark.parametrize("name", ["k∈I", "k′"])
def test_a_parameter_may_not_take_a_keys_name(name):
    with pytest.raises(ValueError, match="kept for an index's keys"):
        summarise(Each(Index("I", k), Step(p=D / k / Param(name))))


def test_only_summaries_that_agree_compose():
    # What one assumed the other need not, and one index name is one key set.
    a, b = step("make", D / "a"), step("make", D / "b")
    with pytest.raises(ValueError, match="different options"):
        par({"a": summarise(a), "b": summarise(b, open_parents=True)})
    over = [Each(Index("I", k), a), Each(Index("I", k, nonempty=True), b)]
    with pytest.raises(ValueError, match="two indexes are named 'I'"):
        summarise(Seq(a=over[0], b=over[1]))


def test_a_clash_may_change_kind_when_bound():
    # Generically the two may be one path; bound, one is made inside the other.
    b = Par(a=step("watch", D / x), b=step("make", D / SubPath("rel")))
    s = summarise(b)
    assert [c.via for c in s.clashes] == ["path"]
    to = {"x": "a", "rel": "a/z"}
    assert not s.bind(to).deterministic
    assert [c.via for c in summarise(Bound(b, to)).clashes] == ["watch"]
    assert check(Bound(b, to), s.bind(to), trees=60)["races"]


def test_layers_rely_on_no_directory_a_part_removes():
    parts = {
        "a": step("delete", D),
        "b": step("make", D / "x"),
        "c": step("make", D / "y"),
    }
    b = Seq(parts)
    assert relax(b, given=[D]) == [["a"], ["b"], ["c"]]
    assert relax(Seq(b=parts["b"], c=parts["c"]), given=[D]) == [["b", "c"]]
    # Run at once, one may make `r/d` where the other may create nothing.
    wrong = Seq(l0=parts["a"], l1=Par(b=parts["b"], c=parts["c"]))
    with pytest.raises(AssertionError):
        sw.audit_same_completions(b, wrong, {}, {}, stingy=[frozenset({"b"})])


def test_layers_and_fusion():
    make, use, drop = (step(r, D / k) for r in ("create", "read", "delete"))
    other = step("create", R / "e" / k)
    steps_ = Seq(make=make, other=other, use=use, drop=drop)
    known = [D, R / "e"]
    assert relax(steps_, given=known) == [["make", "other"], ["use"], ["drop"]]
    assert relax(steps_) == [["make"], ["other", "use"], ["drop"]]
    made, used = Each(KEY, make), Each(KEY, use)
    assert fuse(made, used) == []
    # A step that takes in every key's output is a barrier.
    listed = Each(KEY, step("list", D))
    assert {c.via for c in fuse(made, listed)} == {"path"}
    with pytest.raises(ValueError, match="one index"):
        fuse(made, Each(FULL, use))
    # What a part may remove is not relied on to exist.
    block = Seq(a=step("make", D / "a"), d=step("delete", D), b=step("make", D / "b"))
    assert relax(block, given=[D]) == [["a"], ["d"], ["b"]]


# -- the corpus ------------------------------------------------------------------------

# What each pipeline's instances need to have one end: directories, or None
# where two of its steps may meet whatever exists.
CORPUS = {
    "dataset": ["{root}/tmp", "{root}/shards", "{root}/manifests"],
    "dataset, scratch by shard": None,
    "backfill": ["{root}/data", "{root}/monthly"],
    "sweep": ["{root}/runs"],
    "sweep, selecting early": None,
    "profiles": ["{root}/build/debug", "{root}/build/release", "{root}/dist"],
    "profiles, shared objects": None,
    "grid, one name": None,
    "grid, two levels": ["{root}/results/{model∈grid}"],
    "thumbnails": ["{root}/thumbs/{size∈sizes}px"],
    "publish": ["{root}/tmp", "{root}/out"],
    "publish, one area": None,
    "renames": ["{root}/clean"],
    "renames, days as text": None,
    "tenants": ["{root}/tenants/{tenant∈tenants}/runs"],
}


def test_what_the_corpus_needs_to_have_one_end():
    found = {
        title: s.conditions and [e.pattern for e in s.conditions]
        for title, block in corpus.PIPES.items()
        for s in (summarise(block),)
    }
    assert found == CORPUS


@pytest.mark.parametrize("title", corpus.PIPES)
def test_the_corpus_does_what_its_summary_says(title):
    s = summarise(corpus.PIPES[title])
    keys = corpus.KEYS_OF.get(title, [{}])[0]
    found = corpus.audited(corpus.PIPES[title], s, keys, trees=6, limit=20_000)
    assert found["starts"]
    if s.conditions is None:
        assert found["races"], "a clash no small world shows"


# Two paths for two steps: one inside the other, beside it, or the very one.
# `k` is "d" here, so that `r/{k}/{x}` may share `r/d`.
PAIRS = [
    ("d", "d_x"),
    ("d_x_z", "d"),
    ("d_x", "d_x_z"),
    ("d_x", "d_x"),
    ("d_x", "d_y"),
    ("d_xt", "k_x"),
]


@pytest.mark.parametrize("pair", PAIRS, ids="+".join)
def test_every_pair_of_roles_does_what_its_summary_says(pair):
    # Random terms seldom put the two roles, the missing directory and the
    # umask that a rule turns on in one example. Pairs are few enough for all.
    env = {"x": "a", "y": "b", "k": "d"}
    for a, b in product(ROLES, repeat=2):
        parts = {"a": Step(p=port(a, pair[0])), "b": Step(p=port(b, pair[1]))}
        for block in (Seq(parts), Par(parts)):
            s = summarise(block)
            stingy = [frozenset()]
            if isinstance(block, Par):
                stingy += [frozenset({"a"}), frozenset({"b"})]
            audited("pairs", block, s, (env, {}), stingy=stingy)
            if s.conditions:
                s = s.given(*s.conditions)
                assert s.deterministic
                audited("pairs", block, s, (env, {}), stingy=stingy)


def test_a_step_makes_no_parent_of_what_it_requires():
    # Without `r/d/{x}`, the first step fails, whatever the second does.
    beside = Step(p=port("create", "d_x_z"), q=(D / x / "q").requires(Exists))
    other = Step(p=(D / x / "w").ensures(Exists))
    check(Par(a=beside, b=other), s := summarise(Par(a=beside, b=other)))
    assert s.deterministic
    # Requiring what may be inside it, or what is above it, says nothing.
    for near in (D / T(t"{y}") / "q", D):
        a = Step(p=port("create", "d_x_z"), q=near.requires(Exists))
        s = summarise(Par(a=a, b=other))
        assert [c.pattern for c in s.conditions] == ["r/d/{x}"]
        check(Par(a=a, b=other), s, {"x": "a", "y": "b"})


def test_a_clash_names_the_directory_of_every_key():
    # One key's step makes the directory another step requires of each key.
    fill = Each(Index("I", k), Step(p=(D / k / "z").ensures(Exists)))
    wait = Each(Index("I", k), Step(p=(D / k).requires(Exists)))
    s = summarise(Par(a=fill, b=wait))
    assert {c.pattern for c in s.conditions} == {"r/d/{k∈I}"}
    check(Par(a=fill, b=wait), s.given(*s.conditions))


def test_a_splice_that_varies_leaves_what_follows_unaligned():
    # With rel "." and rel2 "a", key "a" of one is above key "b" of the other.
    up, down = D / SubPath("rel") / k, D / SubPath("rel2") / k
    b = Each(Index("I", k), Step(p=up.ensures(Exists), q=down.ensures(Exists)))
    s = summarise(b)
    assert any(c.via == "path" for c in s.clashes) and s.conditions is None
    found = sw.audit(b, s, {"rel": ".", "rel2": "a"}, TWO)
    assert found["races"]


def test_a_missing_path_is_no_file_that_refutes_a_directory():
    # `File` holds of a missing path (SEMANTICS §10), so once the file is gone
    # it says nothing against `Dir`.
    b = Seq(
        a=Step(p=port("read", "x")),
        b=Step(p=port("delete", "x")),
        c=Step(p=port("watchdir", "x")),
    )
    s = summarise(b)
    assert said(s, "c") == "refuted" and said(s, "c", "dir") != "refuted"
    check(b, s, {"x": "a"})


def test_a_clash_two_equal_keys_show_is_not_shown_of_two():
    # `{k}/d` for two keys is never one path, but may be nested. What `relate`
    # shows is a binding, which may be of equal keys.
    s = summarise(Each(Index("I", k), Step(p=(P(k) / "d").ensures(Exists))))
    assert [c.certainty for c in s.clashes] == ["unknown"]


# What each property must have met for its passing to say anything: a claim
# that no example makes, or no run completes, is not one that was tested.
MET = {
    "every claim": ("completed", "discharged", "entry", "facts", "one end", "races"),
    "open parents": ("completed", "discharged", "entry", "facts", "one end", "races"),
    "bind": ("completed", "discharged", "entry", "facts", "one end", "races"),
    "pairs": ("completed", "discharged", "entry", "facts", "one end", "races"),
    "relax": ("completed",),
    "fuse": ("completed",),
    "par": ("no clash",),
    "keys": ("pairs",),
}


def test_the_claims_were_put_to_the_test():
    # Last in the file: it judges the properties that ran before it, which a
    # selection (``-k``) may have left out.
    for claim, counts in EVIDENCE.items():
        print("EVIDENCE", claim, sorted(counts.items(), key=str))
        missing = [c for c in MET.get(claim, ()) if not counts[c]]
        assert not missing, (claim, missing)
