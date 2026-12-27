/-
  PathFamilies.lean — Symbolic path terms, environments, rendering,
  read-back injectivity (`Same`/`Differ`), four-valued verdict lattice,
  and soundness of prefix-trie / wildcard-bucket + `via="parent"` pruning.
-/

namespace SemanticsLean.PathFamilies

/-! ## Concrete canonical POSIX paths (`SEMANTICS.md` §15) -/

inductive Anchor where
  | rel  -- ""
  | abs  -- "/"
  | dbl  -- "//"
  deriving DecidableEq, Repr, Inhabited

/-- Canonical POSIX path: anchor plus non-empty segment list. -/
structure CPath where
  anchor : Anchor
  segs   : List String
  deriving DecidableEq, Repr, Inhabited

namespace CPath

/-- `p₁` is a prefix of `p₂`. -/
def listPrefix {α : Type} (p₁ p₂ : List α) : Prop :=
  ∃ r, p₂ = p₁ ++ r

/-- `p₁` is a strict prefix of `p₂`. -/
def listStrictPrefix {α : Type} (p₁ p₂ : List α) : Prop :=
  ∃ r, r ≠ [] ∧ p₂ = p₁ ++ r

/-- Exact lexical equality (`SEMANTICS.md` §15). -/
def same (a b : CPath) : Prop := a = b

/-- `a` is strictly inside `b` (`SEMANTICS.md` §15). -/
def inside (a b : CPath) : Prop :=
  a.anchor = b.anchor ∧ listStrictPrefix b.segs a.segs

/-- `a` strictly contains `b` (`SEMANTICS.md` §15). -/
def contains (a b : CPath) : Prop := inside b a

/-- Two paths touch iff one equals, lies inside, or contains the other. -/
def touches (a b : CPath) : Prop :=
  same a b ∨ inside a b ∨ contains a b

theorem listPrefix_refl {α : Type} (xs : List α) : listPrefix xs xs :=
  ⟨[], by simp⟩

theorem listPrefix_trans {α : Type} {a b c : List α}
    (h1 : listPrefix a b) (h2 : listPrefix b c) : listPrefix a c := by
  rcases h1 with ⟨r1, rfl⟩
  rcases h2 with ⟨r2, rfl⟩
  exact ⟨r1 ++ r2, by simp [List.append_assoc]⟩

theorem listPrefix_of_strict {α : Type} {a b : List α} (h : listStrictPrefix a b) :
    listPrefix a b := by
  rcases h with ⟨r, _, rfl⟩
  exact ⟨r, rfl⟩

theorem listStrictPrefix_length_lt {α : Type} {a b : List α} (h : listStrictPrefix a b) :
    a.length < b.length := by
  rcases h with ⟨r, hr, rfl⟩
  cases r with
  | nil => exact absurd rfl hr
  | cons _ _ => simp only [List.length_append, List.length_cons]; omega

theorem listPrefix_total_of_ext {α : Type} {a b c : List α}
    (ha : listPrefix a c) (hb : listPrefix b c) :
    listPrefix a b ∨ listPrefix b a := by
  induction a generalizing b c with
  | nil => left; exact ⟨b, by simp⟩
  | cons x xs ih =>
    cases b with
    | nil => right; exact ⟨x :: xs, by simp⟩
    | cons y ys =>
      rcases ha with ⟨ra, hca⟩
      rcases hb with ⟨rb, hcb⟩
      rw [hca] at hcb
      simp only [List.cons_append, List.cons.injEq] at hcb
      have hxy : x = y := hcb.1
      subst hxy
      rcases ih ⟨ra, rfl⟩ ⟨rb, hcb.2⟩ with ⟨r, hr⟩ | ⟨r, hr⟩
      · left; exact ⟨r, by simp [hr]⟩
      · right; exact ⟨r, by simp [hr]⟩

theorem same_refl (a : CPath) : same a a := rfl
theorem same_symm {a b : CPath} (h : same a b) : same b a := h.symm
theorem same_trans {a b c : CPath} (h1 : same a b) (h2 : same b c) : same a c := h1.trans h2

theorem inside_irrefl (a : CPath) : ¬ inside a a := by
  intro ⟨_, h⟩
  have := listStrictPrefix_length_lt h
  omega

theorem inside_asymm {a b : CPath} (h : inside a b) : ¬ inside b a := by
  intro ⟨_, h2⟩
  have l1 := listStrictPrefix_length_lt h.2
  have l2 := listStrictPrefix_length_lt h2
  omega

theorem inside_trans {a b c : CPath} (h1 : inside a b) (h2 : inside b c) : inside a c := by
  refine ⟨h1.1.trans h2.1, ?_⟩
  rcases h1.2 with ⟨r1, hr1, ha⟩
  rcases h2.2 with ⟨r2, _, hb⟩
  refine ⟨r2 ++ r1, ?_, ?_⟩
  · intro heq
    have := List.append_eq_nil_iff.mp heq
    exact hr1 this.2
  · rw [ha, hb, List.append_assoc]

theorem touches_refl (a : CPath) : touches a a := Or.inl rfl

theorem touches_symm {a b : CPath} (h : touches a b) : touches b a := by
  rcases h with h | h | h
  · exact Or.inl h.symm
  · exact Or.inr (Or.inr h)
  · exact Or.inr (Or.inl h)

/-- Relative join (`SEMANTICS.md` §15.3 (4)): joining a common prefix onto two
    relative paths preserves equality and nesting injectively. -/
def joinRel (p : CPath) (rel : List String) : CPath :=
  { anchor := p.anchor, segs := p.segs ++ rel }

theorem joinRel_injective (p : CPath) (r₁ r₂ : List String) :
    joinRel p r₁ = joinRel p r₂ ↔ r₁ = r₂ := by
  constructor
  · intro h
    simp only [joinRel, CPath.mk.injEq, true_and] at h
    exact List.append_cancel_left h
  · intro h; rw [h]

theorem joinRel_preserves_inside (p : CPath) (r₁ r₂ : List String) :
    inside (joinRel p r₁) (joinRel p r₂) ↔ listStrictPrefix r₂ r₁ := by
  simp only [inside, joinRel, true_and]
  constructor
  · rintro ⟨t, ht, h⟩
    refine ⟨t, ht, ?_⟩
    rw [List.append_assoc] at h
    exact List.append_cancel_left h
  · rintro ⟨t, ht, h⟩
    exact ⟨t, ht, by rw [h, List.append_assoc]⟩

/-- Strict ancestor relation on canonical paths. -/
def strictAncestor (d p : CPath) : Prop := inside p d

/-- Prefix relation on canonical paths (`d = p` or `d` is a strict ancestor of `p`). -/
def isPrefixOf (d p : CPath) : Prop :=
  d.anchor = p.anchor ∧ listPrefix d.segs p.segs

theorem touches_imp_prefix_comparable {a b : CPath} (h : touches a b) :
    a.anchor = b.anchor ∧ (listPrefix a.segs b.segs ∨ listPrefix b.segs a.segs) := by
  rcases h with rfl | ⟨ha, hs⟩ | ⟨ha, hs⟩
  · exact ⟨rfl, Or.inl (listPrefix_refl _)⟩
  · exact ⟨ha, Or.inr (listPrefix_of_strict hs)⟩
  · exact ⟨ha.symm, Or.inl (listPrefix_of_strict hs)⟩

/-- Compute the longest common prefix of two lists. -/
def commonPrefix {α : Type} [DecidableEq α] : List α → List α → List α
  | x :: xs, y :: ys => if x = y then x :: commonPrefix xs ys else []
  | _, _ => []

theorem commonPrefix_isPrefix_left {α : Type} [DecidableEq α] (a b : List α) :
    listPrefix (commonPrefix a b) a := by
  induction a generalizing b with
  | nil => simp [commonPrefix]; exact listPrefix_refl _
  | cons x xs ih =>
    cases b with
    | nil => simp [commonPrefix]; exact ⟨x :: xs, by simp⟩
    | cons y ys =>
      simp only [commonPrefix]
      split
      · rcases ih ys with ⟨r, hr⟩
        exact ⟨r, by simp only [List.cons_append, List.cons.injEq, true_and]; exact hr⟩
      · exact ⟨x :: xs, by simp⟩

theorem commonPrefix_isPrefix_right {α : Type} [DecidableEq α] (a b : List α) :
    listPrefix (commonPrefix a b) b := by
  induction a generalizing b with
  | nil => simp [commonPrefix]; exact ⟨b, by simp⟩
  | cons x xs ih =>
    cases b with
    | nil => simp [commonPrefix]; exact listPrefix_refl _
    | cons y ys =>
      simp only [commonPrefix]
      split
      · next h =>
        subst h
        rcases ih ys with ⟨r, hr⟩
        exact ⟨r, by simp only [List.cons_append, List.cons.injEq, true_and]; exact hr⟩
      · exact ⟨y :: ys, by simp⟩

/-- Maximality of `commonPrefix`: any common prefix of `a` and `b` is a prefix of `commonPrefix a b`. -/
theorem commonPrefix_maximal {α : Type} [DecidableEq α] {d a b : List α}
    (ha : listPrefix d a) (hb : listPrefix d b) :
    listPrefix d (commonPrefix a b) := by
  induction d generalizing a b with
  | nil => exact ⟨commonPrefix a b, by simp⟩
  | cons z zs ih =>
    rcases ha with ⟨ra, rfl⟩
    rcases hb with ⟨rb, rfl⟩
    simp only [List.cons_append, commonPrefix, ↓reduceIte]
    rcases ih ⟨ra, rfl⟩ ⟨rb, rfl⟩ with ⟨r, hr⟩
    exact ⟨r, by simp [hr]⟩

end CPath

/-! ## Symbolic path terms, environments, and rendering -/

inductive PKind where
  | path      -- arbitrary relative/absolute path (head)
  | segment   -- single segment, no '/' or '.' or '..'
  | subpath   -- 0 or more relative segments, no '..'
  | absolute  -- absolute path ('/' or '//')
  deriving DecidableEq, Repr, Inhabited

/-- Template piece within one segment. -/
inductive SegPiece where
  | lit   (s : String)
  | field (name : String)
  deriving DecidableEq, Repr, Inhabited

/-- Core symbolic path term language. -/
inductive Term where
  | lit        (p : CPath)
  | param      (name : String) (kind : PKind)
  | segTmpl    (pieces : List SegPiece)
  | join       (left right : Term)
  | parent     (base : Term)
  | withSuffix (base : Term) (suf : String)
  deriving DecidableEq, Repr, Inhabited

/-- Environment binding parameter names to canonical segment lists (or raw strings). -/
abbrev Env := String → Option CPath

/-- Validity of a segment string (`SEMANTICS.md` §3). -/
def validSegment (s : String) : Bool :=
  s != "" && s != "." && s != ".." && !(s.contains '/')

/-- Join two canonical POSIX paths (an absolute right side replaces the left). -/
def joinPaths (a b : CPath) : CPath :=
  match b.anchor with
  | .rel => { anchor := a.anchor, segs := a.segs ++ b.segs }
  | .abs | .dbl => b

/-- Replace the suffix of the final segment (simplified pure model). -/
def replaceSuffix (name suf : String) : String :=
  match name.splitOn "." with
  | [] => suf
  | [only] => only ++ suf
  | parts => String.intercalate "." (parts.dropLast) ++ suf

/-- Strict reference evaluator `R(e, env)`. Returns `none` on missing or invalid binding. -/
def render (env : Env) : Term → Option CPath
  | .lit p => some p
  | .param name kind =>
    match env name with
    | none => none
    | some v =>
      match kind with
      | .path => some v
      | .absolute => if v.anchor != .rel then some v else none
      | .segment =>
        match v.anchor, v.segs with
        | .rel, [s] => if validSegment s then some v else none
        | _, _ => none
      | .subpath =>
        if v.anchor == .rel && v.segs.all validSegment then some v else none
  | .segTmpl pieces => do
    let text ← pieces.foldlM (fun acc p =>
      match p with
      | .lit s => if !(s.contains '/') then some (acc ++ s) else none
      | .field name =>
        match env name with
        | some { anchor := .rel, segs := [s] } =>
          if !(s.contains '/') then some (acc ++ s) else none
        | _ => none) ""
    if validSegment text then some { anchor := .rel, segs := [text] } else none
  | .join l r => do
    let lp ← render env l
    let rp ← render env r
    some (joinPaths lp rp)
  | .parent base => do
    let bp ← render env base
    some { anchor := bp.anchor, segs := bp.segs.dropLast }
  | .withSuffix base suf => do
    let bp ← render env base
    match bp.segs.getLast? with
    | none => none
    | some last =>
      let next := replaceSuffix last suf
      if validSegment next then
        some { anchor := bp.anchor, segs := bp.segs.dropLast ++ [next] }
      else none

/-! ## Read-back injectivity (`Same` / `Differ`, `SEMANTICS.md` §15.7) -/

/-- When two environments agree on all rendered parameter texts, `render` agrees identically. -/
theorem render_congr (t : Term) (e₁ e₂ : Env) (h : ∀ x, e₁ x = e₂ x) :
    render e₁ t = render e₂ t := by
  have heq : e₁ = e₂ := funext h
  rw [heq]

/-- Read-back injectivity law: if a formatter `fmt` is injective on values `V`
    and a framing context `pre ++ · ++ post` wraps the rendered text, then
    distinct values (`Differ`) never render equal paths. -/
theorem readback_differ_disjoint {V : Type} (fmt : V → String)
    (hInj : ∀ v₁ v₂, fmt v₁ = fmt v₂ → v₁ = v₂)
    (pre post : String) (v₁ v₂ : V) (hDiff : v₁ ≠ v₂) :
    pre ++ fmt v₁ ++ post ≠ pre ++ fmt v₂ ++ post := by
  intro heq
  have h1 := congrArg String.toList heq
  simp only [String.toList_append, List.append_assoc] at h1
  have h2 := List.append_cancel_right (List.append_cancel_left h1)
  have h3 : fmt v₁ = fmt v₂ := by
    have := congrArg String.ofList h2
    simpa [String.ofList_toList] using this
  exact hDiff (hInj v₁ v₂ h3)

/-- Refutation of `Functional` treating equal numeric values as equal text
    (`docs/journal/2026-12-26-research-integration.md` §3):
    with `n₁ = "1", k₁ = ".0x"` and `n₂ = "1.0", k₂ = "x"`, both render `r/1/1.0x`
    even though `k₁ ≠ k₂` (`Differ("k")`) and `1 == 1.0` numerically. -/
theorem equal_value_unequal_text_collision :
    let seg (n k : String) := n ++ k
    let k₁ := ".0x"
    let k₂ := "x"
    k₁ ≠ k₂ ∧ seg "1" k₁ = seg "1.0" k₂ := by
  decide

/-! ## Four-valued verdict lattice (`SEMANTICS.md` §15.2) -/

inductive Verdict where
  | always
  | sometimes
  | never
  | unknown
  deriving DecidableEq, Repr, Inhabited

namespace Verdict

/-- Semantic validity of a verdict with respect to a predicate `P` over bindings `D`. -/
def sound {D : Type} (v : Verdict) (P : D → Prop) : Prop :=
  match v with
  | .always    => ∀ d, P d
  | .sometimes => ∃ d, P d
  | .never     => ¬ ∃ d, P d
  | .unknown   => True

/-- `either` combinator matching `SEMANTICS.md` §15.2 / §15.4:
    `always` if either is `always`; `never` if both are `never`;
    `sometimes` if either is `sometimes`; else `unknown`. -/
def combine : Verdict → Verdict → Verdict
  | .always, _ | _, .always => .always
  | .never, .never => .never
  | .sometimes, _ | _, .sometimes => .sometimes
  | _, _ => .unknown

theorem combine_sound {D : Type} {v₁ v₂ : Verdict} {P Q : D → Prop}
    (h₁ : v₁.sound P) (h₂ : v₂.sound Q) :
    (combine v₁ v₂).sound (fun d => P d ∨ Q d) := by
  cases v₁ <;> cases v₂ <;> simp only [combine, sound] at h₁ h₂ ⊢
  all_goals
    try exact fun d => Or.inl (h₁ d)
    try exact fun d => Or.inr (h₂ d)
    try (rcases h₁ with ⟨d, hd⟩; exact ⟨d, Or.inl hd⟩)
    try (rcases h₂ with ⟨d, hd⟩; exact ⟨d, Or.inr hd⟩)
    try (rintro ⟨d, hp | hq⟩; exact h₁ ⟨d, hp⟩; exact h₂ ⟨d, hq⟩)
    try trivial

/-- Soundness of over-approximation: if `abs` contains `P` and `abs` is empty,
    then `Verdict.never` is sound for `P`. -/
theorem overapprox_never_sound {D : Type} {P abs : D → Prop}
    (hOver : ∀ d, P d → abs d)
    (hEmpty : ¬ ∃ d, abs d) :
    Verdict.never.sound P := by
  rintro ⟨d, hd⟩
  exact hEmpty ⟨d, hOver d hd⟩

/-- Soundness of witness verification: any concrete witness `w` satisfying `P`
    justifies `Verdict.sometimes`. -/
theorem witness_sometimes_sound {D : Type} {P : D → Prop} (w : D) (hw : P w) :
    Verdict.sometimes.sound P :=
  ⟨w, hw⟩

/-- Soundness of `Verdict.always` requires proving `P` for every binding. -/
theorem never_and_sometimes_incompatible {D : Type} {P : D → Prop}
    (hn : Verdict.never.sound P) (hs : Verdict.sometimes.sound P) : False :=
  hn hs

/-- `unknown` is always a safe fallback for any verdict. -/
theorem unknown_sound {D : Type} (P : D → Prop) : Verdict.unknown.sound P := trivial

/-- `combine` is commutative. -/
theorem combine_comm (a b : Verdict) : combine a b = combine b a := by
  cases a <;> cases b <;> rfl

/-- `combine` is associative. -/
theorem combine_assoc (a b c : Verdict) : combine (combine a b) c = combine a (combine b c) := by
  cases a <;> cases b <;> cases c <;> rfl

/-- `combine` is idempotent. -/
theorem combine_idem (a : Verdict) : combine a a = a := by
  cases a <;> rfl

end Verdict

/-! ## Prefix-trie / wildcard-bucket & `via="parent"` pruning soundness -/

/-- A sound static prefix key for a path expression.
    - `wildcard`: no sound static anchor/prefix (e.g. `HeadParam`, deferred unknown anchor).
    - `anchored a pref`: every rendered path starts with anchor `a` and segment prefix `pref`. -/
inductive StaticPrefix where
  | wildcard
  | anchored (anchor : Anchor) (segs : List String)
  deriving DecidableEq, Repr, Inhabited

namespace StaticPrefix

/-- Correctness invariant of a prefix key with respect to a set of concrete paths. -/
def sound (sp : StaticPrefix) (paths : CPath → Prop) : Prop :=
  match sp with
  | .wildcard => True
  | .anchored a pref => ∀ p, paths p → p.anchor = a ∧ CPath.listPrefix pref p.segs

/-- Boolean prefix compatibility test used by the prefix-trie candidate index. -/
def listIsPrefixOf : List String → List String → Bool
  | [], _ => true
  | _ :: _, [] => false
  | x :: xs, y :: ys => x == y && listIsPrefixOf xs ys

theorem listIsPrefixOf_iff {a b : List String} :
    listIsPrefixOf a b = true ↔ CPath.listPrefix a b := by
  induction a generalizing b with
  | nil => simp [listIsPrefixOf, CPath.listPrefix]
  | cons x xs ih =>
    cases b with
    | nil => simp [listIsPrefixOf, CPath.listPrefix]
    | cons y ys =>
      simp only [listIsPrefixOf, Bool.and_eq_true, beq_iff_eq, ih, CPath.listPrefix]
      constructor
      · rintro ⟨rfl, r, hr⟩
        exact ⟨r, by simp [hr]⟩
      · rintro ⟨r, hr⟩
        simp only [List.cons_append, List.cons.injEq] at hr
        exact ⟨hr.1.symm, r, hr.2⟩

/-- Direct-touch candidate predicate: returns `true` whenever two prefix buckets
    could possibly contain touching paths (including wildcard fallback). -/
def compatible : StaticPrefix → StaticPrefix → Bool
  | .wildcard, _ => true
  | _, .wildcard => true
  | .anchored a₁ s₁, .anchored a₂ s₂ =>
    a₁ == a₂ && (listIsPrefixOf s₁ s₂ || listIsPrefixOf s₂ s₁)

/-- **Prefix-trie / wildcard-bucket pruning soundness**:
    if any rendered path `p₁` of `e₁` touches any rendered path `p₂` of `e₂`,
    then their prefix keys are ALWAYS marked `compatible`. -/
theorem pruning_sound {sp₁ sp₂ : StaticPrefix} {e₁ e₂ : CPath → Prop}
    (hs₁ : sp₁.sound e₁) (hs₂ : sp₂.sound e₂)
    {p₁ p₂ : CPath} (h₁ : e₁ p₁) (h₂ : e₂ p₂) (ht : CPath.touches p₁ p₂) :
    compatible sp₁ sp₂ = true := by
  cases sp₁ with
  | wildcard => rfl
  | anchored a₁ s₁ =>
    cases sp₂ with
    | wildcard => rfl
    | anchored a₂ s₂ =>
      simp only [compatible, Bool.and_eq_true, beq_iff_eq, Bool.or_eq_true, listIsPrefixOf_iff]
      obtain ⟨ha₁, hp₁⟩ := hs₁ p₁ h₁
      obtain ⟨ha₂, hp₂⟩ := hs₂ p₂ h₂
      obtain ⟨hp_anc, hp_cmp⟩ := CPath.touches_imp_prefix_comparable ht
      refine ⟨by rw [← ha₁, hp_anc, ha₂], ?_⟩
      rcases hp_cmp with h12 | h21
      · exact CPath.listPrefix_total_of_ext (CPath.listPrefix_trans hp₁ h12) hp₂
      · rcases CPath.listPrefix_total_of_ext hp₁ (CPath.listPrefix_trans hp₂ h21) with h | h
        · exact Or.inl h
        · exact Or.inr h

/-- Contrapositive form: pruning incompatible pairs NEVER drops a touching pair. -/
theorem incompatible_disjoint {sp₁ sp₂ : StaticPrefix} {e₁ e₂ : CPath → Prop}
    (hs₁ : sp₁.sound e₁) (hs₂ : sp₂.sound e₂)
    (hInc : compatible sp₁ sp₂ = false) :
    ∀ p₁ p₂, e₁ p₁ → e₂ p₂ → ¬ CPath.touches p₁ p₂ := by
  intro p₁ p₂ h₁ h₂ ht
  have := pruning_sound hs₁ hs₂ h₁ h₂ ht
  simp [hInc] at this

/-! ### `via="parent"` soundness across disjoint sibling prefixes -/

/-- Exact `via="parent"` candidate predicate:
    two anchored paths `p₁`, `p₂` may conflict via a missing shared ancestor
    even when their literal prefixes are disjoint (e.g. `a/b/x` vs `a/c/y`).
    The index keeps a pair whenever:
    - either side is `wildcard`, OR
    - both sides are `anchored` at the same anchor and some strict ancestor
      prefix of `commonPrefix s₁ s₂` is not guaranteed in `existing`
      (or they are already directly `compatible`).
    Note: `existing` is treated conservatively as a decidable predicate on
    `(Anchor, List String)` of paths guaranteed to exist before the pipeline runs. -/
def parentCompatible (existing : CPath → Bool) : StaticPrefix → StaticPrefix → Bool
  | .wildcard, _ => true
  | _, .wildcard => true
  | .anchored a₁ s₁, .anchored a₂ s₂ =>
    if a₁ != a₂ then false
    else if listIsPrefixOf s₁ s₂ || listIsPrefixOf s₂ s₁ then true
    else
      let lcp := CPath.commonPrefix s₁ s₂
      -- Non-empty LCP: a shared directory `lcp` (or ancestor of `lcp`) may be missing
      -- unless `lcp` itself is in `existing` (assuming `existing` is ancestor-closed).
      match lcp with
      | [] => !existing { anchor := a₁, segs := [] }
      | _  => !existing { anchor := a₁, segs := lcp }

/-- Assumption that `existing` is ancestor-closed (if a directory exists, its ancestors exist). -/
def ancestorClosed (existing : CPath → Bool) : Prop :=
  ∀ p q, CPath.isPrefixOf p q → existing q = true → existing p = true

/-- **Soundness of `via="parent"` pruning**:
    if `p₁` (in `e₁`) and `p₂` (in `e₂`) share a strict ancestor `d` that is NOT
    guaranteed to exist (`existing d = false`), then `parentCompatible` returns `true`!
    Thus NO `via="parent"` conflict is ever dropped by the prefix trie. -/
theorem parent_pruning_sound {existing : CPath → Bool} (hClosed : ancestorClosed existing)
    {sp₁ sp₂ : StaticPrefix} {e₁ e₂ : CPath → Prop}
    (hs₁ : sp₁.sound e₁) (hs₂ : sp₂.sound e₂)
    {p₁ p₂ d : CPath} (h₁ : e₁ p₁) (h₂ : e₂ p₂)
    (hd₁ : CPath.strictAncestor d p₁) (hd₂ : CPath.strictAncestor d p₂)
    (hMiss : existing d = false) :
    parentCompatible existing sp₁ sp₂ = true := by
  cases sp₁ with
  | wildcard => rfl
  | anchored a₁ s₁ =>
    cases sp₂ with
    | wildcard => rfl
    | anchored a₂ s₂ =>
      obtain ⟨ha₁, hp₁⟩ := hs₁ p₁ h₁
      obtain ⟨ha₂, hp₂⟩ := hs₂ p₂ h₂
      have haEq : a₁ = a₂ := by rw [← ha₁, hd₁.1, ← hd₂.1, ha₂]
      simp only [parentCompatible, bne_iff_ne, haEq, ne_eq, not_true_eq_false, ↓reduceIte]
      by_cases hCompat : listIsPrefixOf s₁ s₂ || listIsPrefixOf s₂ s₁
      · simp [hCompat]
      · simp only [Bool.not_eq_true] at hCompat
        simp only [hCompat, Bool.false_eq_true, ↓reduceIte]
        have hd_in_s₁ : CPath.listPrefix d.segs s₁ ∨ CPath.listPrefix s₁ d.segs :=
          CPath.listPrefix_total_of_ext (CPath.listPrefix_of_strict hd₁.2) hp₁
        have hd_in_s₂ : CPath.listPrefix d.segs s₂ ∨ CPath.listPrefix s₂ d.segs :=
          CPath.listPrefix_total_of_ext (CPath.listPrefix_of_strict hd₂.2) hp₂
        have hd_le_lcp : CPath.listPrefix d.segs (CPath.commonPrefix s₁ s₂) := by
          rcases hd_in_s₁ with hds1 | hs1d
          · rcases hd_in_s₂ with hds2 | hs2d
            · exact CPath.commonPrefix_maximal hds1 hds2
            · exfalso
              have h21 : listIsPrefixOf s₂ s₁ = true :=
                listIsPrefixOf_iff.mpr (CPath.listPrefix_trans hs2d hds1)
              simp [h21] at hCompat
          · rcases hd_in_s₂ with hds2 | hs2d
            · exfalso
              have h12 : listIsPrefixOf s₁ s₂ = true :=
                listIsPrefixOf_iff.mpr (CPath.listPrefix_trans hs1d hds2)
              simp [h12] at hCompat
            · exfalso
              rcases CPath.listPrefix_total_of_ext hs1d hs2d with h12 | h21
              · simp [listIsPrefixOf_iff.mpr h12] at hCompat
              · simp [listIsPrefixOf_iff.mpr h21] at hCompat
        have hd_anc_eq : d.anchor = a₂ := by rw [← hd₁.1, ha₁, haEq]
        have hNotEx : existing { anchor := a₂, segs := CPath.commonPrefix s₁ s₂ } = false := by
          cases hEx : existing { anchor := a₂, segs := CPath.commonPrefix s₁ s₂ }
          · rfl
          · exfalso
            have := hClosed d { anchor := a₂, segs := CPath.commonPrefix s₁ s₂ } ⟨hd_anc_eq, hd_le_lcp⟩ hEx
            simp [hMiss] at this
        cases hLcp : CPath.commonPrefix s₁ s₂ with
        | nil => simp [hLcp] at hNotEx; simp [hNotEx]
        | cons x xs => simp [hLcp] at hNotEx; simp [hNotEx]

/-- Concrete sibling demonstration (`a/b/x` vs `a/c/y`):
    1. Disjoint for direct `touch` (`compatible = false`).
    2. KEPT for `via="parent"` when `a` may be missing (`parentCompatible = true`).
    3. Safely pruned for `via="parent"` when `a` (and its root) are guaranteed `existing`. -/
theorem sibling_parent_example :
    let sp₁ := StaticPrefix.anchored .abs ["a", "b", "x"]
    let sp₂ := StaticPrefix.anchored .abs ["a", "c", "y"]
    let onlyRoot : CPath → Bool := fun p => p.anchor == .abs && p.segs.isEmpty
    let withA    : CPath → Bool := fun p => p.anchor == .abs && (p.segs == [] || p.segs == ["a"])
    compatible sp₁ sp₂ = false ∧
    parentCompatible onlyRoot sp₁ sp₂ = true ∧
    parentCompatible withA sp₁ sp₂ = false := by
  decide

/-! ### Exact `EffectGraph` index invariants (matching `src/wend/effects.py` design) -/

/-- Anchor key distinguishing literal anchors from shared `HeadParam` anchors. -/
inductive AnchorKey where
  | lit  (a : Anchor)
  | head (paramName : String)
  deriving DecidableEq, Repr, Inhabited

/-- Anchor compatibility rule:
    literal anchors `/`, `//`, `""` are pairwise disjoint;
    a `HeadAnchor` is conservatively compatible with every anchor. -/
def anchorCompatible : AnchorKey → AnchorKey → Bool
  | .head _, _ => true
  | _, .head _ => true
  | .lit a₁, .lit a₂ => a₁ == a₂

/-- An `AnchorKey` sounds a concrete `Anchor` when either it is a `HeadAnchor`
    or it equals `.lit a`. -/
def AnchorKey.matches (k : AnchorKey) (a : Anchor) : Prop :=
  match k with
  | .head _ => True
  | .lit ka => ka = a

theorem anchorCompatible_sound {k₁ k₂ : AnchorKey} {a : Anchor}
    (h₁ : k₁.matches a) (h₂ : k₂.matches a) :
    anchorCompatible k₁ k₂ = true := by
  cases k₁ <;> cases k₂ <;> simp only [AnchorKey.matches, anchorCompatible] at h₁ h₂ ⊢
  subst h₁; subst h₂; simp

/-- Prefix entry with `AnchorKey` matching `src/wend/effects.py` candidate index. -/
inductive IndexPrefix where
  | wild
  | prefixed (anchor : AnchorKey) (segs : List String)
  deriving DecidableEq, Repr, Inhabited

def IndexPrefix.sound (ip : IndexPrefix) (paths : CPath → Prop) : Prop :=
  match ip with
  | .wild => True
  | .prefixed k pref => ∀ p, paths p → k.matches p.anchor ∧ CPath.listPrefix pref p.segs

def IndexPrefix.compatible : IndexPrefix → IndexPrefix → Bool
  | .wild, _ => true
  | _, .wild => true
  | .prefixed k₁ s₁, .prefixed k₂ s₂ =>
    anchorCompatible k₁ k₂ && (listIsPrefixOf s₁ s₂ || listIsPrefixOf s₂ s₁)

/-- Soundness of `IndexPrefix.compatible` for path-touching links (`Dependency`,
    `Hazard`, `Conflict(via="path")`). -/
theorem indexPrefix_compatible_sound {ip₁ ip₂ : IndexPrefix} {e₁ e₂ : CPath → Prop}
    (hs₁ : ip₁.sound e₁) (hs₂ : ip₂.sound e₂)
    {p₁ p₂ : CPath} (h₁ : e₁ p₁) (h₂ : e₂ p₂) (ht : CPath.touches p₁ p₂) :
    IndexPrefix.compatible ip₁ ip₂ = true := by
  cases ip₁ with
  | wild => rfl
  | prefixed k₁ s₁ =>
    cases ip₂ with
    | wild => rfl
    | prefixed k₂ s₂ =>
      simp only [IndexPrefix.compatible, Bool.and_eq_true, Bool.or_eq_true, listIsPrefixOf_iff]
      obtain ⟨hk₁, hp₁⟩ := hs₁ p₁ h₁
      obtain ⟨hk₂, hp₂⟩ := hs₂ p₂ h₂
      obtain ⟨hp_anc, hp_cmp⟩ := CPath.touches_imp_prefix_comparable ht
      rw [← hp_anc] at hk₂
      refine ⟨anchorCompatible_sound hk₁ hk₂, ?_⟩
      rcases hp_cmp with h12 | h21
      · exact CPath.listPrefix_total_of_ext (CPath.listPrefix_trans hp₁ h12) hp₂
      · exact CPath.listPrefix_total_of_ext hp₁ (CPath.listPrefix_trans hp₂ h21)

/-- Bucket key for `via="parent"` missing-ancestor pruning:
    either conservative `missAll` (wildcard or missing anchor), or the shortest
    prefix of `segs` whose directory is not guaranteed to exist. -/
inductive ParentBucket where
  | missAll
  | atPrefix (anchor : AnchorKey) (segs : List String)
  deriving DecidableEq, Repr, Inhabited

/-- Compute the shortest missing prefix of `s` under guaranteed-existing predicate `ex`. -/
def firstMissingPrefix (ex : Anchor → List String → Bool) (a : Anchor)
    (acc : List String) : List String → List String
  | [] => acc
  | seg :: rest =>
    let next := acc ++ [seg]
    if ex a next then firstMissingPrefix ex a next rest else next

/-- Every segment list returned by `firstMissingPrefix` is a prefix of `acc ++ rest`,
    and if `d` is a prefix of `acc ++ rest` with `ex a d = false` and `ex` is
    ancestor-closed, then `d` is prefix-comparable with `firstMissingPrefix` (in fact,
    `firstMissingPrefix` is a prefix of `d` whenever `acc` is already known existing). -/
theorem firstMissingPrefix_isPrefix {ex : Anchor → List String → Bool} {a : Anchor}
    (acc rest : List String) :
    CPath.listPrefix (firstMissingPrefix ex a acc rest) (acc ++ rest) := by
  induction rest generalizing acc with
  | nil => simp [firstMissingPrefix]; exact CPath.listPrefix_refl _
  | cons seg rest ih =>
    simp only [firstMissingPrefix]
    split
    · have h := ih (acc ++ [seg])
      simpa [List.append_assoc] using h
    · exact ⟨rest, by simp [List.append_assoc]⟩

theorem firstMissingPrefix_eq_of_prefix_missing {ex : Anchor → List String → Bool} {a : Anchor}
    (hClosed : ∀ u v, CPath.listPrefix u v → ex a v = true → ex a u = true)
    (acc rest d : List String)
    (hAcc : ex a acc = true)
    (hMiss : ex a d = false)
    (hPre : CPath.listPrefix d (firstMissingPrefix ex a acc rest)) :
    d = firstMissingPrefix ex a acc rest := by
  induction rest generalizing acc with
  | nil =>
    simp only [firstMissingPrefix] at hPre ⊢
    have := hClosed d acc hPre hAcc
    simp [hMiss] at this
  | cons seg rest ih =>
    simp only [firstMissingPrefix] at hPre ⊢
    split at hPre
    · next hNext =>
      simp only [hNext, ↓reduceIte]
      exact ih (acc ++ [seg]) hNext hPre
    · next hNotNext =>
      simp only [hNotNext, Bool.false_eq_true, ↓reduceIte]
      rcases hPre with ⟨r, hr⟩
      cases r with
      | nil => simpa using hr.symm
      | cons z zs =>
        exfalso
        have hSub : CPath.listPrefix d acc := by
          have hLen : d.length ≤ acc.length := by
            have := congrArg List.length hr
            simp only [List.length_append, List.length_cons, List.length_nil] at this
            omega
          rcases CPath.listPrefix_total_of_ext ⟨z :: zs, hr⟩ ⟨[seg], rfl⟩ with h | h
          · exact h
          · rcases h with ⟨t, ht⟩
            have hT : t.length = 0 := by
              have := congrArg List.length ht
              simp only [List.length_append] at this
              omega
            have : t = [] := List.eq_nil_of_length_eq_zero hT
            subst this
            simp only [List.append_nil] at ht
            have := hClosed d acc (by rw [ht]; exact CPath.listPrefix_refl _) hAcc
            simp [hMiss] at this
        have := hClosed d acc hSub hAcc
        simp [hMiss] at this

/-- Parent-bucket assignment matching `src/wend/effects.py`. -/
def toParentBucket (ex : Anchor → List String → Bool) : IndexPrefix → ParentBucket
  | .wild => .missAll
  | .prefixed (.head _) _ => .missAll
  | .prefixed (.lit a) segs =>
    if !ex a [] then .missAll
    else .atPrefix (.lit a) (firstMissingPrefix ex a [] segs)

def parentBucketCompatible : ParentBucket → ParentBucket → Bool
  | .missAll, _ => true
  | _, .missAll => true
  | .atPrefix k₁ u, .atPrefix k₂ v =>
    if k₁ != k₂ then true  -- matches `_shared_parent` returning `(True, None)` when anchors differ
    else listIsPrefixOf u v || listIsPrefixOf v u

/-- **Soundness of `toParentBucket` / `parentBucketCompatible`** (`via="parent"`):
    whenever `p₁` and `p₂` share a strict ancestor `d` that is NOT guaranteed
    to exist (`ex d.anchor d.segs = false`), their parent buckets are ALWAYS compatible! -/
theorem parentBucket_pruning_sound {ex : Anchor → List String → Bool}
    (hClosed : ∀ a u v, CPath.listPrefix u v → ex a v = true → ex a u = true)
    {ip₁ ip₂ : IndexPrefix} {e₁ e₂ : CPath → Prop}
    (hs₁ : ip₁.sound e₁) (hs₂ : ip₂.sound e₂)
    {p₁ p₂ d : CPath} (h₁ : e₁ p₁) (h₂ : e₂ p₂)
    (hd₁ : CPath.strictAncestor d p₁) (hd₂ : CPath.strictAncestor d p₂)
    (hMiss : ex d.anchor d.segs = false) :
    parentBucketCompatible (toParentBucket ex ip₁) (toParentBucket ex ip₂) = true := by
  cases ip₁ with
  | wild => rfl
  | prefixed k₁ s₁ =>
    cases k₁ with
    | head _ => rfl
    | lit a₁ =>
      cases ip₂ with
      | wild => cases toParentBucket ex (.prefixed (.lit a₁) s₁) <;> rfl
      | prefixed k₂ s₂ =>
        cases k₂ with
        | head _ => cases toParentBucket ex (.prefixed (.lit a₁) s₁) <;> rfl
        | lit a₂ =>
          simp only [toParentBucket]
          split
          · rfl
          · next hEx1 =>
            split
            · rfl
            · next hEx2 =>
              simp only [Bool.not_eq_true, Bool.not_eq_false'] at hEx1 hEx2
              obtain ⟨ha₁, hp₁⟩ := hs₁ p₁ h₁
              obtain ⟨ha₂, hp₂⟩ := hs₂ p₂ h₂
              simp only [AnchorKey.matches] at ha₁ ha₂
              have haEq : a₁ = a₂ := by rw [ha₁, hd₁.1, ← hd₂.1, ha₂]
              subst haEq
              simp only [parentBucketCompatible, bne_self_eq_false, Bool.false_eq_true, ↓reduceIte,
                Bool.or_eq_true, listIsPrefixOf_iff]
              have hdA : d.anchor = a₁ := by rw [← hd₁.1, ha₁]
              rw [hdA] at hMiss
              have hF1 : CPath.listPrefix (firstMissingPrefix ex a₁ [] s₁) p₁.segs :=
                CPath.listPrefix_trans (by simpa using firstMissingPrefix_isPrefix (ex := ex) (a := a₁) [] s₁) hp₁
              have hF2 : CPath.listPrefix (firstMissingPrefix ex a₁ [] s₂) p₂.segs :=
                CPath.listPrefix_trans (by simpa using firstMissingPrefix_isPrefix (ex := ex) (a := a₁) [] s₂) hp₂
              have hCmp1 : CPath.listPrefix (firstMissingPrefix ex a₁ [] s₁) d.segs ∨
                  CPath.listPrefix d.segs (firstMissingPrefix ex a₁ [] s₁) :=
                CPath.listPrefix_total_of_ext hF1 (CPath.listPrefix_of_strict hd₁.2)
              have hCmp2 : CPath.listPrefix (firstMissingPrefix ex a₁ [] s₂) d.segs ∨
                  CPath.listPrefix d.segs (firstMissingPrefix ex a₁ [] s₂) :=
                CPath.listPrefix_total_of_ext hF2 (CPath.listPrefix_of_strict hd₂.2)
              rcases hCmp1 with h1d | hd1
              · rcases hCmp2 with h2d | hd2
                · exact CPath.listPrefix_total_of_ext h1d h2d
                · exact Or.inl (CPath.listPrefix_trans h1d hd2)
              · rcases hCmp2 with h2d | hd2
                · exact Or.inr (CPath.listPrefix_trans h2d hd1)
                · have heq1 := firstMissingPrefix_eq_of_prefix_missing (hClosed a₁) [] s₁ d.segs hEx1 hMiss hd1
                  rw [← heq1]
                  exact Or.inl hd2

/-! ### Sound static prefix extraction for symbolic `Term`s -/

/-- Returns `some p` when `t` is statically guaranteed to render to the single path `p`. -/
def extractExact : Term → Option CPath
  | .lit p => some p
  | .join l r =>
    match extractExact l, extractExact r with
    | some lp, some rp => some (joinPaths lp rp)
    | _, _ => none
  | .parent base =>
    match extractExact base with
    | some bp => some { anchor := bp.anchor, segs := bp.segs.dropLast }
    | none => none
  | .withSuffix base suf =>
    match extractExact base with
    | some bp =>
      match bp.segs.getLast? with
      | none => none
      | some last =>
        let next := replaceSuffix last suf
        if validSegment next then
          some { anchor := bp.anchor, segs := bp.segs.dropLast ++ [next] }
        else none
    | none => none
  | .param _ _ | .segTmpl _ => none

theorem extractExact_sound (t : Term) (p : CPath) (h : extractExact t = some p) :
    ∀ env q, render env t = some q → q = p := by
  induction t generalizing p with
  | lit lp =>
    intro env q hq
    simp only [extractExact, Option.some.injEq] at h
    simp only [render, Option.some.injEq] at hq
    exact hq.symm.trans h
  | param _ _ => simp [extractExact] at h
  | segTmpl _ => simp [extractExact] at h
  | join l r ihl ihr =>
    intro env q hq
    simp only [extractExact] at h
    cases hl : extractExact l with
    | none => simp [hl] at h
    | some lp =>
      cases hr : extractExact r with
      | none => simp [hl, hr] at h
      | some rp =>
        simp only [hl, hr, Option.some.injEq] at h
        subst h
        simp only [render, bind, Option.bind] at hq
        cases hql : render env l with
        | none => simp [hql] at hq
        | some lq =>
          cases hqr : render env r with
          | none => simp [hql, hqr] at hq
          | some rq =>
            simp only [hql, hqr, Option.some.injEq] at hq
            subst hq
            rw [ihl lp hl env lq hql, ihr rp hr env rq hqr]
  | parent base ih =>
    intro env q hq
    simp only [extractExact] at h
    cases hb : extractExact base with
    | none => simp [hb] at h
    | some bp =>
      simp only [hb, Option.some.injEq] at h
      subst h
      simp only [render, bind, Option.bind] at hq
      cases hqb : render env base with
      | none => simp [hqb] at hq
      | some bq =>
        simp only [hqb, Option.some.injEq] at hq
        subst hq
        rw [ih bp hb env bq hqb]
  | withSuffix base suf ih =>
    intro env q hq
    simp only [extractExact] at h
    cases hb : extractExact base with
    | none => simp [hb] at h
    | some bp =>
      simp only [hb] at h
      simp only [render, bind, Option.bind] at hq
      cases hqb : render env base with
      | none => simp [hqb] at hq
      | some bq =>
        have hEq := ih bp hb env bq hqb
        subst hEq
        simp only [hqb] at hq
        rw [h] at hq
        exact Option.some.inj hq.symm

/-- Extract a sound static prefix from a symbolic `Term`.
    Extends segment prefixes across `join l r` when `l` is statically exact,
    keeps `l`'s prefix when `r` is statically relative, and falls back to `wildcard`
    whenever the anchor or leading segments cannot be bounded statically. -/
def extract (t : Term) : StaticPrefix :=
  match extractExact t with
  | some p => .anchored p.anchor p.segs
  | none =>
    match t with
    | .lit p => .anchored p.anchor p.segs
    | .param _ _ => .wildcard
    | .segTmpl _ => .anchored .rel []
    | .join l r =>
      match extractExact l, extract l, extract r with
      | some lp, _, .anchored .rel rs => .anchored lp.anchor (lp.segs ++ rs)
      | none, .anchored a ls, .anchored .rel _ => .anchored a ls
      | _, _, _ => .wildcard
    | .parent base =>
      match extract base with
      | .anchored a segs => .anchored a segs.dropLast
      | .wildcard => .wildcard
    | .withSuffix base _ =>
      match extract base with
      | .anchored a segs => .anchored a segs.dropLast
      | .wildcard => .wildcard

/-- Soundness of `extract` against the strict reference evaluator `render`:
    every successfully rendered path matches the extracted `StaticPrefix`. -/
theorem extract_sound (t : Term) :
    (extract t).sound (fun p => ∃ env, render env t = some p) := by
  induction t with
  | lit p =>
    intro q ⟨_, hq⟩
    simp only [render, Option.some.injEq] at hq
    subst hq
    exact ⟨rfl, CPath.listPrefix_refl _⟩
  | param _ _ =>
    simp [extract, extractExact, sound]
  | segTmpl pieces =>
    intro q ⟨env, hq⟩
    simp only [render, bind, Option.bind] at hq
    split at hq
    · contradiction
    · dsimp only at hq
      split at hq
      · simp only [Option.some.injEq] at hq
        subst hq
        exact ⟨rfl, ⟨_, rfl⟩⟩
      · contradiction
  | join l r ihl ihr =>
    unfold extract
    cases hEx : extractExact (.join l r) with
    | some p =>
      intro q ⟨env, hq⟩
      have heq := extractExact_sound (.join l r) p hEx env q hq
      subst heq
      exact ⟨rfl, CPath.listPrefix_refl _⟩
    | none =>
      cases hExL : extractExact l with
      | some lp =>
        cases hr : extract r with
        | wildcard => simp only [hExL, hr, sound]
        | anchored ar rs =>
          cases ar with
          | abs | dbl => simp only [hExL, hr, sound]
          | rel =>
            simp only [hExL, hr, sound]
            intro q ⟨env, hq⟩
            simp only [render, bind, Option.bind] at hq
            cases hql : render env l with
            | none => simp [hql] at hq
            | some lq =>
              cases hqr : render env r with
              | none => simp [hql, hqr] at hq
              | some rq =>
                simp only [hql, hqr, Option.some.injEq] at hq
                subst hq
                have hEqL := extractExact_sound l lp hExL env lq hql
                subst hEqL
                rw [hr] at ihr
                simp only [sound] at ihr
                obtain ⟨hrA, hrP⟩ := ihr rq ⟨env, hqr⟩
                simp only [joinPaths, hrA]
                rcases hrP with ⟨tail, htail⟩
                exact ⟨trivial, ⟨tail, by rw [htail, List.append_assoc]⟩⟩
      | none =>
        cases hl : extract l with
        | wildcard => simp only [hExL, hl, sound]
        | anchored a ls =>
          cases hr : extract r with
          | wildcard => simp only [hExL, hl, hr, sound]
          | anchored ar rs =>
            cases ar with
            | abs | dbl => simp only [hExL, hl, hr, sound]
            | rel =>
              simp only [hExL, hl, hr, sound]
              intro q ⟨env, hq⟩
              simp only [render, bind, Option.bind] at hq
              cases hql : render env l with
              | none => simp [hql] at hq
              | some lq =>
                cases hqr : render env r with
                | none => simp [hql, hqr] at hq
                | some rq =>
                  simp only [hql, hqr, Option.some.injEq] at hq
                  subst hq
                  rw [hl] at ihl
                  rw [hr] at ihr
                  simp only [sound] at ihl ihr
                  obtain ⟨hlA, hlP⟩ := ihl lq ⟨env, hql⟩
                  obtain ⟨hrA, _⟩ := ihr rq ⟨env, hqr⟩
                  simp only [joinPaths, hrA]
                  exact ⟨hlA, CPath.listPrefix_trans hlP ⟨rq.segs, rfl⟩⟩
  | parent base ih =>
    unfold extract
    cases hEx : extractExact (.parent base) with
    | some p =>
      intro q ⟨env, hq⟩
      have heq := extractExact_sound (.parent base) p hEx env q hq
      subst heq
      exact ⟨rfl, CPath.listPrefix_refl _⟩
    | none =>
      cases hb : extract base with
      | wildcard => simp only [hb, sound]
      | anchored a segs =>
        simp only [hb, sound]
        intro q ⟨env, hq⟩
        simp only [render, bind, Option.bind] at hq
        cases hqb : render env base with
        | none => simp [hqb] at hq
        | some bp =>
          simp only [hqb, Option.some.injEq] at hq
          subst hq
          rw [hb] at ih
          simp only [sound] at ih
          obtain ⟨hA, hP⟩ := ih bp ⟨env, hqb⟩
          refine ⟨hA, ?_⟩
          rcases hP with ⟨tail, htail⟩
          cases tail with
          | nil =>
            simp only [List.append_nil] at htail
            rw [htail]
            exact CPath.listPrefix_refl _
          | cons t ts =>
            rw [htail, List.dropLast_append_of_ne_nil (List.cons_ne_nil t ts)]
            have hDrop : CPath.listPrefix segs.dropLast segs := by
              cases hS : segs.reverse with
              | nil =>
                have : segs = [] := List.reverse_eq_nil_iff.mp hS
                subst this; exact CPath.listPrefix_refl _
              | cons z zs =>
                have : segs = zs.reverse ++ [z] := by
                  have := congrArg List.reverse hS
                  simpa [List.reverse_reverse, List.reverse_cons] using this
                rw [this, List.dropLast_concat]
                exact ⟨[z], rfl⟩
            exact CPath.listPrefix_trans hDrop ⟨(t :: ts).dropLast, rfl⟩
  | withSuffix base suf ih =>
    unfold extract
    cases hEx : extractExact (.withSuffix base suf) with
    | some p =>
      intro q ⟨env, hq⟩
      have heq := extractExact_sound (.withSuffix base suf) p hEx env q hq
      subst heq
      exact ⟨rfl, CPath.listPrefix_refl _⟩
    | none =>
      cases hb : extract base with
      | wildcard => simp only [hb, sound]
      | anchored a segs =>
        simp only [hb, sound]
        intro q ⟨env, hq⟩
        simp only [render, bind, Option.bind] at hq
        cases hqb : render env base with
        | none => simp [hqb] at hq
        | some bp =>
          simp only [hqb] at hq
          rw [hb] at ih
          simp only [sound] at ih
          obtain ⟨hA, hP⟩ := ih bp ⟨env, hqb⟩
          cases hLast : bp.segs.getLast? with
          | none => simp [hLast] at hq
          | some last =>
            simp only [hLast] at hq
            split at hq
            · simp only [Option.some.injEq] at hq
              subst hq
              refine ⟨hA, ?_⟩
              rcases hP with ⟨tail, htail⟩
              cases tail with
              | nil =>
                simp only [List.append_nil] at htail
                rw [htail]
                exact ⟨[replaceSuffix last suf], rfl⟩
              | cons t ts =>
                rw [htail, List.dropLast_append_of_ne_nil (List.cons_ne_nil t ts)]
                have hDrop : CPath.listPrefix segs.dropLast segs := by
                  cases hS : segs.reverse with
                  | nil =>
                    have : segs = [] := List.reverse_eq_nil_iff.mp hS
                    subst this; exact CPath.listPrefix_refl _
                  | cons z zs =>
                    have : segs = zs.reverse ++ [z] := by
                      have := congrArg List.reverse hS
                      simpa [List.reverse_reverse, List.reverse_cons] using this
                    rw [this, List.dropLast_concat]
                    exact ⟨[z], rfl⟩
                exact CPath.listPrefix_trans hDrop ⟨(t :: ts).dropLast ++ [replaceSuffix last suf], by simp [List.append_assoc]⟩
            · simp at hq

end StaticPrefix

end SemanticsLean.PathFamilies
