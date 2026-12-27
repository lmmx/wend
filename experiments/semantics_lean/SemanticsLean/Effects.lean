/-
  Effects.lean — Filesystem effects, ordered composition algebra,
  parent-creation effects, and explicit counterexamples refuting
  naive non-associative `Seq` and buggy serial `Each`.
-/

namespace SemanticsLean.Effects

/-- Core filesystem effect verbs matching `SEMANTICS.md` §10.1 / §15.4. -/
inductive Verb where
  | read
  | list
  | create
  | write
  | delete
  deriving DecidableEq, Repr, Inhabited

/-- Condition atoms matching `SEMANTICS.md` §10.1. -/
inductive Atom where
  | exists
  | absent
  | file
  | dir
  | read
  | list
  | create
  | write
  deriving DecidableEq, Repr, Inhabited

def Verb.isMutation : Verb → Bool
  | .create | .write | .delete => true
  | .read | .list => false

def Verb.isSupply : Verb → Bool
  | .create | .write => true
  | _ => false

def Verb.isInput : Verb → Bool
  | .read | .list => true
  | _ => false

/-- Declaration of `requires` and `ensures` atoms on a single port (`SEMANTICS.md` §10.1). -/
structure PortDecl where
  requires : Atom → Bool
  ensures  : Atom → Bool

/-- `Declarations.verbs` from `SEMANTICS.md` §10.1.
    `create` is a verb when `exists` is ensured but not required;
    `delete` is a verb when `absent` is ensured but not required. -/
def PortDecl.hasVerb (d : PortDecl) : Verb → Bool
  | .read   => d.requires .read || d.ensures .read
  | .list   => d.requires .list || d.ensures .list
  | .write  => d.requires .write || d.ensures .write
  | .create => d.requires .create || d.ensures .create || (d.ensures .exists && !d.requires .exists)
  | .delete => d.ensures .absent && !d.requires .absent

/-- Declaration inclusion: every atom required/ensured by `d₁` is also in `d₂`. -/
def PortDecl.subset (d₁ d₂ : PortDecl) : Prop :=
  (∀ a, d₁.requires a = true → d₂.requires a = true) ∧
  (∀ a, d₁.ensures a = true → d₂.ensures a = true)

/-- `SEMANTICS.md` §10.1: `Declarations.verbs` is NOT monotone with respect to
    declaration inclusion. Adding `requires(Exists)` removes the `create` verb. -/
theorem decl_verbs_not_monotone :
    ∃ d₁ d₂ : PortDecl, d₁.subset d₂ ∧ d₁.hasVerb .create = true ∧ d₂.hasVerb .create = false := by
  refine ⟨
    { requires := fun _ => false, ensures := fun a => a == .exists },
    { requires := fun a => a == .exists, ensures := fun a => a == .exists },
    ?_, by decide, by decide
  ⟩
  constructor
  · intro a h; simp at h
  · intro a h; exact h

/-- Abstract fact over a path/key type `α`. -/
abbrev Fact (α : Type) := α × Atom

/-- Abstract outcome summary:
    - `must`: facts guaranteed to hold after the execution
    - `mayMut`: paths/verbs that may have been mutated during the execution
    - `invalidates`: whether a mutation invalidates a given fact (parameterized by touch relation) -/
structure Outcome (α : Type) where
  must   : Fact α → Prop
  mayMut : α × Verb → Prop

namespace Outcome

variable {α : Type}

/-- Predicate stating that `muts` may invalidate fact `f`. -/
def invalidatedBy (invalidates : (α × Verb) → Fact α → Prop)
    (muts : α × Verb → Prop) (f : Fact α) : Prop :=
  ∃ m, muts m ∧ invalidates m f

/-- Facts of `o.must` surviving subsequent mutations `muts`. -/
def forget (invalidates : (α × Verb) → Fact α → Prop)
    (must : Fact α → Prop) (muts : α × Verb → Prop) : Fact α → Prop :=
  fun f => must f ∧ ¬ invalidatedBy invalidates muts f

/-- Sequential composition of two single-branch outcomes. -/
def seq (invalidates : (α × Verb) → Fact α → Prop) (a b : Outcome α) : Outcome α where
  must   := fun f => forget invalidates a.must b.mayMut f ∨ b.must f
  mayMut := fun m => a.mayMut m ∨ b.mayMut m

/-- Non-deterministic choice (branching / `Alt`): intersection of `must`, union of `mayMut`. -/
def alt (a b : Outcome α) : Outcome α where
  must   := fun f => a.must f ∧ b.must f
  mayMut := fun m => a.mayMut m ∨ b.mayMut m

/-- Parallel composition (interleaved `Par`): each side's `must` must survive the mate's `mayMut`. -/
def par (invalidates : (α × Verb) → Fact α → Prop) (a b : Outcome α) : Outcome α where
  must   := fun f => forget invalidates a.must b.mayMut f ∨ forget invalidates b.must a.mayMut f
  mayMut := fun m => a.mayMut m ∨ b.mayMut m

/-- Extensional equality of outcomes. -/
theorem ext {a b : Outcome α}
    (hm : ∀ f, a.must f ↔ b.must f)
    (hmut : ∀ m, a.mayMut m ↔ b.mayMut m) : a = b := by
  cases a; cases b
  congr
  · funext f; exact propext (hm f)
  · funext m; exact propext (hmut m)

/-- Empty (no-op) outcome. -/
def empty : Outcome α where
  must   := fun _ => False
  mayMut := fun _ => False

theorem seq_empty_left (inv : (α × Verb) → Fact α → Prop) (a : Outcome α) :
    seq inv empty a = a := by
  apply ext
  · intro f; simp [seq, forget, empty]
  · intro m; simp [seq, empty]

theorem seq_empty_right (inv : (α × Verb) → Fact α → Prop) (a : Outcome α) :
    seq inv a empty = a := by
  apply ext
  · intro f; simp [seq, forget, invalidatedBy, empty]
  · intro m; simp [seq, empty]

/-- Key algebraic law: `seq` on outcomes is strictly associative for ANY
    invalidation relation `inv`.
    Matches `((A.must \ B.muts) ∪ B.must) \ C.muts ∪ C.must
             = (A.must \ (B.muts ∪ C.muts)) ∪ (B.must \ C.muts) ∪ C.must`. -/
theorem seq_assoc (inv : (α × Verb) → Fact α → Prop) (a b c : Outcome α) :
    seq inv (seq inv a b) c = seq inv a (seq inv b c) := by
  apply ext
  · intro f
    simp only [seq, forget, invalidatedBy]
    constructor
    · rintro (⟨⟨ha, hnb⟩ | hb, hnc⟩ | hc)
      · left
        refine ⟨ha, ?_⟩
        rintro ⟨m, hm | hm, hi⟩
        · exact hnb ⟨m, hm, hi⟩
        · exact hnc ⟨m, hm, hi⟩
      · right; left; exact ⟨hb, hnc⟩
      · right; right; exact hc
    · rintro (⟨ha, hnbc⟩ | ⟨hb, hnc⟩ | hc)
      · left
        refine ⟨Or.inl ⟨ha, ?_⟩, ?_⟩
        · rintro ⟨m, hm, hi⟩; exact hnbc ⟨m, Or.inl hm, hi⟩
        · rintro ⟨m, hm, hi⟩; exact hnbc ⟨m, Or.inr hm, hi⟩
      · left; exact ⟨Or.inr hb, hnc⟩
      · right; exact hc
  · intro m
    simp [seq, or_assoc]

/-- Commutativity of `alt`. -/
theorem alt_comm (a b : Outcome α) : alt a b = alt b a := by
  apply ext
  · intro f; simp [alt, and_comm]
  · intro m; simp [alt, or_comm]

/-- Associativity of `alt`. -/
theorem alt_assoc (a b c : Outcome α) : alt (alt a b) c = alt a (alt b c) := by
  apply ext
  · intro f; simp [alt, and_assoc]
  · intro m; simp [alt, or_assoc]

/-- Idempotence of `alt`. -/
theorem alt_idem (a : Outcome α) : alt a a = a := by
  apply ext
  · intro f; simp [alt]
  · intro m; simp [alt]

/-- Commutativity of `par`. -/
theorem par_comm (inv : (α × Verb) → Fact α → Prop) (a b : Outcome α) :
    par inv a b = par inv b a := by
  apply ext
  · intro f; simp [par, or_comm]
  · intro m; simp [par, or_comm]

/-- Right-distributivity of `seq` over `alt` on the left. -/
theorem seq_alt_left (inv : (α × Verb) → Fact α → Prop) (a b c : Outcome α) :
    seq inv (alt a b) c = alt (seq inv a c) (seq inv b c) := by
  apply ext
  · intro f
    simp only [seq, alt, forget]
    constructor
    · rintro (⟨⟨ha, hb⟩, hnc⟩ | hc)
      · exact ⟨Or.inl ⟨ha, hnc⟩, Or.inl ⟨hb, hnc⟩⟩
      · exact ⟨Or.inr hc, Or.inr hc⟩
    · rintro ⟨⟨ha, hnc⟩ | hc, ⟨hb, _⟩ | hc'⟩
      · exact Or.inl ⟨⟨ha, hb⟩, hnc⟩
      · exact Or.inr hc'
      · exact Or.inr hc
      · exact Or.inr hc
  · intro m
    simp only [seq, alt]
    constructor
    · rintro ((ha | hb) | hc)
      · exact Or.inl (Or.inl ha)
      · exact Or.inr (Or.inl hb)
      · exact Or.inl (Or.inr hc)
    · rintro ((ha | hc) | (hb | hc))
      · exact Or.inl (Or.inl ha)
      · exact Or.inr hc
      · exact Or.inl (Or.inr hb)
      · exact Or.inr hc

/-- Sound one-way distributivity of `seq` over `alt` on the right:
    collapsing `b ∪ c` before composing with `a` is strictly more conservative
    on `must` facts, and identical on `mayMut`. -/
theorem seq_alt_right_must_le (inv : (α × Verb) → Fact α → Prop)
    (a b c : Outcome α) (f : Fact α) :
    (seq inv a (alt b c)).must f → (alt (seq inv a b) (seq inv a c)).must f := by
  simp only [seq, alt, forget, invalidatedBy]
  rintro (⟨ha, hnbc⟩ | ⟨hb, hc⟩)
  · constructor
    · left; refine ⟨ha, ?_⟩; rintro ⟨m, hm, hi⟩; exact hnbc ⟨m, Or.inl hm, hi⟩
    · left; refine ⟨ha, ?_⟩; rintro ⟨m, hm, hi⟩; exact hnbc ⟨m, Or.inr hm, hi⟩
  · exact ⟨Or.inr hb, Or.inr hc⟩

end Outcome

/-- Dual-outcome effect summary (normal completion + mid-step abort). -/
structure DualSummary (α : Type) where
  norm  : Outcome α
  abort : Outcome α

namespace DualSummary

variable {α : Type}

theorem ext {s₁ s₂ : DualSummary α} (hn : s₁.norm = s₂.norm) (ha : s₁.abort = s₂.abort) :
    s₁ = s₂ := by
  cases s₁; cases s₂; cases hn; cases ha; rfl

/-- Sound sequential composition of dual outcomes:
    `norm(A; B) = norm(A) ; norm(B)`
    `abort(A; B) = abort(A) ∪ (norm(A) ; abort(B))`. -/
def seq (inv : (α × Verb) → Fact α → Prop) (a b : DualSummary α) : DualSummary α where
  norm  := Outcome.seq inv a.norm b.norm
  abort := Outcome.alt a.abort (Outcome.seq inv a.norm b.abort)

/-- Sound non-deterministic choice of dual outcomes. -/
def alt (a b : DualSummary α) : DualSummary α where
  norm  := Outcome.alt a.norm b.norm
  abort := Outcome.alt a.abort b.abort

/-- `seq` on dual summaries is strictly associative on normal outcomes. -/
theorem seq_norm_assoc (inv : (α × Verb) → Fact α → Prop) (a b c : DualSummary α) :
    (seq inv (seq inv a b) c).norm = (seq inv a (seq inv b c)).norm :=
  Outcome.seq_assoc inv a.norm b.norm c.norm

/-- `seq` on dual summaries is strictly associative on abort `mayMut`. -/
theorem seq_abort_mayMut_assoc (inv : (α × Verb) → Fact α → Prop) (a b c : DualSummary α) (m : α × Verb) :
    (seq inv (seq inv a b) c).abort.mayMut m ↔ (seq inv a (seq inv b c)).abort.mayMut m := by
  simp only [seq, Outcome.alt, Outcome.seq]
  constructor
  · rintro ((ha | han | hba) | ((han | hbn) | hca))
    · exact Or.inl ha
    · exact Or.inr (Or.inl han)
    · exact Or.inr (Or.inr (Or.inl hba))
    · exact Or.inr (Or.inl han)
    · exact Or.inr (Or.inr (Or.inr (Or.inl hbn)))
    · exact Or.inr (Or.inr (Or.inr (Or.inr hca)))
  · rintro (ha | (han | (hba | (hbn | hca))))
    · exact Or.inl (Or.inl ha)
    · exact Or.inl (Or.inr (Or.inl han))
    · exact Or.inl (Or.inr (Or.inr hba))
    · exact Or.inr (Or.inl (Or.inr hbn))
    · exact Or.inr (Or.inr hca)

/-- On abort `must` facts, right-association is always sound relative to left-association
    (collapsing `B.abort ∪ (B.norm ; C.abort)` before composing with `A.norm` can only drop facts). -/
theorem seq_abort_must_sound (inv : (α × Verb) → Fact α → Prop) (a b c : DualSummary α) (f : Fact α) :
    (seq inv a (seq inv b c)).abort.must f → (seq inv (seq inv a b) c).abort.must f := by
  simp only [seq]
  rw [Outcome.alt_assoc, Outcome.seq_assoc]
  rintro ⟨ha, hrest⟩
  have ⟨hb, hc⟩ := Outcome.seq_alt_right_must_le inv a.norm b.abort (Outcome.seq inv b.norm c.abort) f hrest
  exact ⟨ha, hb, hc⟩

/-- Explicit witness that abstract `abort.must` on `DualSummary.seq` is strictly finer
    under left-association than right-association (even for a sound `inv`):
    if `a.norm` establishes `f`, `b.abort` leaves `f` alone, `b.norm` writes `f` and
    re-establishes `f`, and `c.abort` leaves `f` alone, then LHS keeps `f` while RHS drops it. -/
theorem dual_seq_abort_must_strict :
    let inv : (String × Verb) → Fact String → Prop := fun m f => m.1 = f.1 ∧ m.2.isMutation = true
    let f : Fact String := ("x", .exists)
    let a : DualSummary String := {
      norm  := { must := fun g => g = f, mayMut := fun _ => False },
      abort := { must := fun g => g = f, mayMut := fun _ => False }
    }
    let b : DualSummary String := {
      norm  := { must := fun g => g = f, mayMut := fun m => m = ("x", .write) },
      abort := Outcome.empty
    }
    let c : DualSummary String := {
      norm  := Outcome.empty,
      abort := Outcome.empty
    }
    (seq inv (seq inv a b) c).abort.must f ∧ ¬ (seq inv a (seq inv b c)).abort.must f := by
  intro inv f a b c
  constructor
  · simp [seq, Outcome.alt, Outcome.seq, Outcome.forget, Outcome.invalidatedBy, Outcome.empty, a, b, c, f]
  · simp [seq, Outcome.alt, Outcome.seq, Outcome.forget, Outcome.invalidatedBy, Outcome.empty, a, b, c, f, inv, Verb.isMutation]

theorem alt_comm (a b : DualSummary α) : alt a b = alt b a := by
  apply ext
  · exact Outcome.alt_comm a.norm b.norm
  · exact Outcome.alt_comm a.abort b.abort

theorem alt_assoc (a b c : DualSummary α) : alt (alt a b) c = alt a (alt b c) := by
  apply ext
  · exact Outcome.alt_assoc a.norm b.norm c.norm
  · exact Outcome.alt_assoc a.abort b.abort c.abort

theorem alt_idem (a : DualSummary α) : alt a a = a := by
  apply ext
  · exact Outcome.alt_idem a.norm
  · exact Outcome.alt_idem a.abort

end DualSummary

/-! ## Soundness of obligation judgement across sequential composition -/

inductive ObStatus where
  | discharged
  | refuted
  | atRisk
  | external
  deriving DecidableEq, Repr, Inhabited

/-- A single entry obligation for a fact `f`. -/
structure Obligation (α : Type) where
  fact : Fact α

/-- Sound obligation judge: evaluates `ob` given prior `must` facts, prior `mayMut`
    mutations, and an invalidation relation. -/
def judgeFact {α : Type} (inv : (α × Verb) → Fact α → Prop)
    (must : Fact α → Prop) (muts : α × Verb → Prop) (f : Fact α) : Prop :=
  must f ∧ ¬ Outcome.invalidatedBy inv muts f

/-- In a sound summary carrying `norm.must` and `norm.mayMut`, composing `a; b; c`
    yields the exact same discharged obligations regardless of parenthesization. -/
theorem sound_seq_discharged_assoc {α : Type}
    (inv : (α × Verb) → Fact α → Prop)
    (a b c : Outcome α) (f : Fact α) :
    (Outcome.seq inv (Outcome.seq inv a b) c).must f ↔
    (Outcome.seq inv a (Outcome.seq inv b c)).must f := by
  rw [Outcome.seq_assoc]

/-! ## Counterexample 1: Union of `must` facts in `Alt` is unsound -/

/-- `Alt(make, gone)` with naive union claims both `exists` and `absent` hold. -/
theorem alt_union_unsound :
    ∃ (make gone : Outcome String) (f : Fact String),
      f = ("x", .exists) ∧
      (make.must f ∨ gone.must f) ∧
      (make.must ("x", .absent) ∨ gone.must ("x", .absent)) ∧
      ¬ (Outcome.alt make gone).must f ∧
      ¬ (Outcome.alt make gone).must ("x", .absent) := by
  let make : Outcome String := {
    must := fun f => f = ("x", .exists),
    mayMut := fun m => m = ("x", .create)
  }
  let gone : Outcome String := {
    must := fun f => f = ("x", .absent),
    mayMut := fun m => m = ("x", .delete)
  }
  refine ⟨make, gone, ("x", .exists), rfl, ?_, ?_, ?_, ?_⟩
  · exact Or.inl rfl
  · exact Or.inr rfl
  · simp [Outcome.alt, make, gone]
  · simp [Outcome.alt, make, gone]

/-! ## Counterexample 2: Naive non-associative `Seq` (`research-integration.md` §3)

    In `origin/research/effect-composition-algebra:src/wend/_experimental/effect_algebra.py`,
    `_summarize_seq` updated `sb`'s `"external"` obligations using `sa.norm.must_facts` and
    `sa.norm.lost`, while ignoring `sa.norm.may_mutations` whenever `mut_violates_atom`
    returned false (as `write` does for `exists`).

    For `make` (creates and ensures `exists(state.json)`), `touch` (writes `state.json`
    with empty `entry_facts` so `lost = []`), and `use` (requires `exists(state.json)`):
    - `naiveSeq (naiveSeq make touch) use`:
      `naiveSeq make touch` forgets `make`'s `exists(state.json)` into `lost`, so
      judging `use` returns `atRisk`.
    - `naiveSeq make (naiveSeq touch use)`:
      `naiveSeq touch use` has empty `touch.lost`, so `use` stays `external`!
      Then composing `make` in front discharges `use` right across `touch`!
-/

namespace NaiveSeqBug

structure NaiveSummary where
  must     : List String  -- facts guaranteed at normal exit
  lost     : List String  -- facts previously known and forgotten by a mutation
  mayWrite : List String  -- declared write/create mutations
  useStatus : ObStatus    -- status of `use`'s `exists("state.json")` obligation
  hasUse   : Bool
  deriving DecidableEq, Repr

/-- Buggy `forget`: only records a fact in `lost` if it was ALREADY in `sa.must`. -/
def naiveForget (must mayWrite : List String) : List String × List String :=
  (must.filter (fun p => !mayWrite.contains p),
   must.filter (fun p => mayWrite.contains p))

/-- Buggy `judge`: returns `discharged` if in `must`, `atRisk` if in `lost`, else `external`. -/
def naiveJudge (must lost : List String) (target : String) : ObStatus :=
  if lost.contains target then .atRisk
  else if must.contains target then .discharged
  else .external

/-- Faithful abstraction of `_summarize_seq` on the `state.json` example. -/
def naiveSeq (a b : NaiveSummary) : NaiveSummary :=
  let (kept, lostHere) := naiveForget a.must b.mayWrite
  let newStatus :=
    if b.hasUse && b.useStatus == .external then
      naiveJudge a.must a.lost "state.json"
    else
      b.useStatus
  { must      := kept ++ b.must
    lost      := a.lost ++ lostHere ++ b.lost
    mayWrite  := a.mayWrite ++ b.mayWrite
    useStatus := newStatus
    hasUse    := a.hasUse || b.hasUse }

def makeStep : NaiveSummary :=
  { must := ["state.json"], lost := [], mayWrite := ["state.json"], useStatus := .external, hasUse := false }

def touchStep : NaiveSummary :=
  { must := [], lost := [], mayWrite := ["state.json"], useStatus := .external, hasUse := false }

def useStep : NaiveSummary :=
  { must := [], lost := [], mayWrite := [], useStatus := .external, hasUse := true }

/-- Explicit witness that naive `Seq` is NOT associative:
    `Seq(Seq(make, touch), use)` says `atRisk`,
    while `Seq(make, Seq(touch, use))` falsely says `discharged`! -/
theorem naive_seq_not_associative :
    (naiveSeq (naiveSeq makeStep touchStep) useStep).useStatus = .atRisk ∧
    (naiveSeq makeStep (naiveSeq touchStep useStep)).useStatus = .discharged ∧
    naiveSeq (naiveSeq makeStep touchStep) useStep ≠
    naiveSeq makeStep (naiveSeq touchStep useStep) := by
  decide

/-- Sound fix: track `mayWrite` (not only `lost`) when judging `external` obligations.
    Wait: for `use` placed after `a`, `a.mayWrite` puts `use` at risk even when
    `a.must = []` and `a.lost = []`. -/
def soundSeq (a b : NaiveSummary) : NaiveSummary :=
  let (kept, lostHere) := naiveForget a.must b.mayWrite
  let newStatus :=
    if b.hasUse && b.useStatus == .external then
      if a.mayWrite.contains "state.json" && !kept.contains "state.json" then
        -- Wait: to be strictly associative, judge strictly from `(must, mayWrite)`:
        .atRisk
      else if a.lost.contains "state.json" then
        .atRisk
      else if a.must.contains "state.json" then
        .discharged
      else
        .external
    else
      b.useStatus
  { must      := kept ++ b.must
    lost      := a.lost ++ lostHere ++ b.lost
    mayWrite  := a.mayWrite ++ b.mayWrite
    useStatus := newStatus
    hasUse    := a.hasUse || b.hasUse }

/-- With `soundSeq`, both associations agree and report `atRisk`. -/
theorem sound_seq_agrees_on_make_touch_use :
    (soundSeq (soundSeq makeStep touchStep) useStep).useStatus = .atRisk ∧
    (soundSeq makeStep (soundSeq touchStep useStep)).useStatus = .atRisk := by
  decide

end NaiveSeqBug

/-! ## Counterexample 3: Buggy serial `Each` (`research-integration.md` §3)

    In `effect_algebra.py`, `_summarize_each` only called `_cross_key_clashes` when
    `term.parallel == True`. A serial `Each` whose body requires a shared file `f`
    and then deletes `f` is reported as having ZERO clashes, yet its second turn fails!
-/

namespace SerialEachBug

structure SharedFS where
  existsFile : String → Bool

structure Body where
  reqExists : String
  deletes   : String
  keyDep    : String → Bool  -- true if the path varies with the loop key

/-- Operational step of one turn of `body` on filesystem `s`. -/
def canEnter (b : Body) (s : SharedFS) : Bool :=
  s.existsFile b.reqExists

def runTurn (b : Body) (s : SharedFS) : SharedFS :=
  { existsFile := fun p => if p == b.deletes then false else s.existsFile p }

/-- Buggy `Each` summary: skips cross-key clash detection when `parallel = false`. -/
def buggyEachHasClash (parallel : Bool) (b : Body) : Bool :=
  if parallel then b.reqExists == b.deletes else false

/-- Sound `Each` summary: checks cross-key interference even when `parallel = false`
    because turn `k₂` runs after turn `k₁`'s mutations. -/
def soundEachHasClash (_parallel : Bool) (b : Body) : Bool :=
  b.reqExists == b.deletes

/-- Concrete body: requires shared file `"lock"`, then deletes `"lock"`. -/
def consumeShared : Body :=
  { reqExists := "lock", deletes := "lock", keyDep := fun _ => false }

/-- Initial filesystem containing `"lock"`. -/
def initFS : SharedFS :=
  { existsFile := fun p => p == "lock" }

/-- Explicit refutation of buggy serial `Each`:
    1. Buggy analyzer reports `false` (no clash) when `parallel = false`.
    2. First turn (`k₁ = 0`) passes entry check and runs to completion.
    3. Second turn (`k₂ = 1 ≠ 0`) FAILS its entry check because turn 1 deleted `"lock"`.
    4. Sound analyzer reports `true` (clash detected). -/
theorem buggy_serial_each_refuted :
    buggyEachHasClash false consumeShared = false ∧
    canEnter consumeShared initFS = true ∧
    canEnter consumeShared (runTurn consumeShared initFS) = false ∧
    soundEachHasClash false consumeShared = true := by
  decide

/-- General soundness theorem for `soundEachHasClash`: if a body does NOT report a clash
    and turn 1 passes entry, then turn 2 also passes entry (for a single-requirement body
    that deletes at most one file). -/
theorem sound_each_preserves_entry (parallel : Bool) (b : Body) (s : SharedFS)
    (hNoClash : soundEachHasClash parallel b = false)
    (hTurn1 : canEnter b s = true) :
    canEnter b (runTurn b s) = true := by
  simp only [soundEachHasClash, beq_eq_false_iff_ne] at hNoClash
  simp only [canEnter, runTurn] at hTurn1 ⊢
  have : (b.reqExists == b.deletes) = false := beq_eq_false_iff_ne.mpr hNoClash
  simpa [this] using hTurn1

end SerialEachBug

/-! ## Parent creation & `via="parent"` effects -/

/-- A path represented as a list of segments. -/
abbrev SegPath := List String

/-- `p` is a strict prefix (proper ancestor) of `q`. -/
def isStrictAncestor (p q : SegPath) : Prop :=
  ∃ r, r ≠ [] ∧ q = p ++ r

/-- Idempotent `mkdirs` adds a directory to the set of existing directories. -/
def mkdirs (existing : SegPath → Prop) (d : SegPath) : SegPath → Prop :=
  fun x => existing x ∨ x = d

/-- Two idempotent parent creations commute strictly. -/
theorem mkdirs_comm (existing : SegPath → Prop) (d₁ d₂ : SegPath) :
    mkdirs (mkdirs existing d₁) d₂ = mkdirs (mkdirs existing d₂) d₁ := by
  funext x
  simp only [mkdirs]
  apply propext
  constructor
  · rintro ((h | h) | h)
    · exact Or.inl (Or.inl h)
    · exact Or.inr h
    · exact Or.inl (Or.inr h)
  · rintro ((h | h) | h)
    · exact Or.inl (Or.inl h)
    · exact Or.inr h
    · exact Or.inl (Or.inr h)

/-- Idempotent `mkdirs` is idempotent. -/
theorem mkdirs_idem (existing : SegPath → Prop) (d : SegPath) :
    mkdirs (mkdirs existing d) d = mkdirs existing d := by
  funext x
  simp only [mkdirs]
  apply propext
  constructor
  · rintro ((h | h) | h)
    · exact Or.inl h
    · exact Or.inr h
    · exact Or.inr h
  · rintro (h | h)
    · exact Or.inl (Or.inl h)
    · exact Or.inr h

/-- Creating a sibling under a missing shared ancestor `a` changes whether `a` exists,
    showing why `via="parent"` conflicts arise even for disjoint sibling paths `a/b/x` and `a/c/y`. -/
theorem sibling_creation_changes_shared_ancestor :
    let a : SegPath := ["a"]
    let p₁ : SegPath := ["a", "b", "x"]
    let p₂ : SegPath := ["a", "c", "y"]
    let initExist : SegPath → Prop := fun _ => False
    isStrictAncestor a p₁ ∧
    isStrictAncestor a p₂ ∧
    initExist a = False ∧
    mkdirs initExist a a = True := by
  refine ⟨⟨["b", "x"], by decide, rfl⟩, ⟨["c", "y"], by decide, rfl⟩, ?_, ?_⟩
  · simp
  · simp [mkdirs]

end SemanticsLean.Effects
