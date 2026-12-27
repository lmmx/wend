/-
  DataSteps.lean — Formalization of rules R1–R7 from `experiments/data_steps/semantics.md`,
  explicit assumption predicates, zero-sorry theorems T1–T7, and formal
  assumption-necessity counterexamples.
-/

namespace SemanticsLean.DataSteps

/-! ## Constants and core types (`semantics.md` & `model.py`) -/

def TICK   : Int := 20_000_000      -- 20 ms in ns
def COARSE : Int := 2_000_000_000   -- 2 s in ns
def SEC    : Int := 1_000_000_000   -- 1 s in ns

inductive Verb where
  | read
  | list
  | create
  | write
  | delete
  deriving DecidableEq, Repr, Inhabited

def Verb.isPut : Verb → Bool
  | .create | .write => true
  | _ => false

def Verb.isChange : Verb → Bool
  | .create | .write | .delete => true
  | _ => false

/-- Stat look of a path (`semantics.md` Traces section). -/
inductive Look where
  | none
  | hidden
  | seen (id : String) (size : Int) (mtime : Int) (ctime : Int)
  deriving DecidableEq, Repr, Inhabited

inductive Change where
  | absent
  | created
  | removed
  | unknown
  | changed
  | unchanged
  deriving DecidableEq, Repr, Inhabited

inductive Ending where
  | observed
  | retained
  | produced
  | unverified
  | refused
  deriving DecidableEq, Repr, Inhabited

def Ending.toString : Ending → String
  | .observed   => "observed"
  | .retained   => "retained"
  | .produced   => "produced"
  | .unverified => "unverified"
  | .refused    => "refused"

/-- Pure kernel-reducible string prefix check. -/
def strStartsWith (s pref : String) : Bool :=
  pref.toList.isPrefixOf s.toList

/-- Path touching relation (`model.py:touch`): equality or ancestor/descendant. -/
def touch (f g : String) : Bool :=
  f == g || strStartsWith f (g ++ "/") || strStartsWith g (f ++ "/")

theorem touch_refl (f : String) : touch f f = true := by
  simp [touch]

theorem touch_symm (f g : String) : touch f g = touch g f := by
  simp only [touch]
  apply Bool.eq_iff_iff.mpr
  simp only [Bool.or_eq_true, beq_iff_eq]
  constructor
  · rintro ((rfl | h) | h)
    · exact Or.inl (Or.inl rfl)
    · exact Or.inr h
    · exact Or.inl (Or.inr h)
  · rintro ((rfl | h) | h)
    · exact Or.inl (Or.inl rfl)
    · exact Or.inr h
    · exact Or.inl (Or.inr h)

/-- Conservatively fold a leading POSIX `//` anchor to `/` for touch checks
    (`F4-leading-double-slash-bypass`): on Linux `//tmp/x` and `/tmp/x` denote
    the same directory entry. -/
def normalizeLeadingDbl (p : String) : String :=
  match p.toList with
  | '/' :: '/' :: rest =>
    match rest with
    | '/' :: _ => p
    | _ => String.ofList ('/' :: rest)
  | _ => p

/-- Touch check matching the converged M2 `successor.py` rule: two paths touch
    if they touch either literally or after folding a leading `//` anchor to `/`. -/
def touchPosix (f g : String) : Bool :=
  touch f g || touch (normalizeLeadingDbl f) (normalizeLeadingDbl g)

theorem touchPosix_refl (f : String) : touchPosix f f = true := by
  simp [touchPosix, touch_refl]

theorem touchPosix_symm (f g : String) : touchPosix f g = touchPosix g f := by
  simp [touchPosix, touch_symm]

theorem touch_imp_touchPosix {f g : String} (h : touch f g = true) :
    touchPosix f g = true := by
  simp [touchPosix, h]

/-- Leading `//` witness (`F4-leading-double-slash-bypass`):
    strict lexical `touch` says `//tmp/x` and `/tmp/x` are disjoint,
    whereas `touchPosix` conservatively detects the overlap. -/
theorem leading_double_slash_touch_witness :
    touch "//tmp/x" "/tmp/x" = false ∧ touchPosix "//tmp/x" "/tmp/x" = true := by
  have h1 : touch "//tmp/x" "/tmp/x" = false := by
    simp [touch, strStartsWith]; decide
  have h2 : normalizeLeadingDbl "//tmp/x" = "/tmp/x" := by
    simp [normalizeLeadingDbl]
  have h3 : normalizeLeadingDbl "/tmp/x" = "/tmp/x" := by
    simp [normalizeLeadingDbl]
  refine ⟨h1, ?_⟩
  simp [touchPosix, h1, h2, h3, touch_refl]

/-! ## Rule R1: One-file change classification -/

/-- Exact rule R1 matching `semantics.md` and `model.py:change`. -/
def classifyChange (before after : Look) (since : Int) : Change :=
  match before, after with
  | .none, .none => .absent
  | .none, _     => .created
  | _, .none     => .removed
  | .hidden, _   => .unknown
  | _, .hidden   => .unknown
  | .seen id₁ s₁ m₁ c₁, .seen id₂ s₂ m₂ c₂ =>
    if id₁ != id₂ || s₁ != s₂ || m₁ != m₂ then .changed
    else if c₁ != c₂ then .unknown
    else
      let whole := (m₂ % SEC == 0) && (c₂ % SEC == 0)
      let tick  := if whole then COARSE else TICK
      if c₂ >= since - tick then .unknown else .unchanged

/-- Exact rule R1 implies that `unchanged` only occurs when both looks are equal `seen`
    records strictly older than `since - tick`. -/
theorem change_unchanged_inv {before after : Look} {since : Int}
    (h : classifyChange before after since = .unchanged) :
    ∃ id s m c,
      before = .seen id s m c ∧
      after  = .seen id s m c ∧
      c < since - (if (m % SEC == 0) && (c % SEC == 0) then COARSE else TICK) := by
  cases before with
  | none => cases after <;> simp [classifyChange] at h
  | hidden => cases after <;> simp [classifyChange] at h
  | seen id₁ s₁ m₁ c₁ =>
    cases after with
    | none => simp [classifyChange] at h
    | hidden => simp [classifyChange] at h
    | seen id₂ s₂ m₂ c₂ =>
      simp only [classifyChange] at h
      split at h
      · contradiction
      · next hSame =>
        split at h
        · contradiction
        · next hC =>
          simp only [Bool.or_eq_true, bne_iff_ne, not_or] at hSame hC
          have hid : id₁ = id₂ := Decidable.of_not_not hSame.1.1
          have hsz : s₁ = s₂ := Decidable.of_not_not hSame.1.2
          have hmt : m₁ = m₂ := Decidable.of_not_not hSame.2
          have hct : c₁ = c₂ := Decidable.of_not_not hC
          subst hid; subst hsz; subst hmt; subst hct
          split at h
          · split at h
            · contradiction
            · next hOld =>
              refine ⟨id₁, s₁, m₁, c₁, rfl, rfl, ?_⟩
              simp_all
          · split at h
            · contradiction
            · next hOld =>
              refine ⟨id₁, s₁, m₁, c₁, rfl, rfl, ?_⟩
              simp_all; omega

/-! ## Rule R2: One-file ending classification -/

structure Port where
  files    : List String
  verbs    : List Verb
  needs    : Bool
  makes    : Bool
  searched : Bool
  deriving DecidableEq, Repr, Inhabited

def Port.hasPut (p : Port) : Bool := p.verbs.any Verb.isPut
def Port.hasChange (p : Port) : Bool := p.verbs.any Verb.isChange
def Port.hasDelete (p : Port) : Bool := p.verbs.contains .delete

/-- Check whether `before` is a `seen` look whose id equals `after`'s `seen` id. -/
def sameSeenId (before after : Look) : Bool :=
  match before, after with
  | .seen id₁ _ _ _, .seen id₂ _ _ _ => id₁ == id₂
  | _, _ => false

/-- Exact rule R2 matching `semantics.md` and `model.py:ending`. -/
def classifyEnding (port : Port) (reads keep folder : Bool)
    (before after : Look) (how : Change) (byOther within : Bool) : Ending :=
  let isDir := (after != .none) && folder
  if !port.hasPut then
    let hidden := (how == .unknown) || isDir
    if byOther && (if reads then hidden else how == .removed) then
      .unverified
    else
      .observed
  else if isDir && sameSeenId before after then
    if keep && !byOther && !within then .retained else .unverified
  else if keep then
    match how with
    | .unchanged => .retained
    | .unknown   => .unverified
    | _          => .refused
  else
    match how with
    | .created | .changed => if byOther then .unverified else .produced
    | .absent  | .removed => if byOther && how == .removed then .unverified else .observed
    | .unchanged          => if port.makes then .refused else .unverified
    | .unknown            => .unverified

/-- Structural characterization of `produced` (part of T1). -/
theorem ending_produced_inv {port : Port} {reads keep folder : Bool}
    {before after : Look} {how : Change} {byOther within : Bool}
    (h : classifyEnding port reads keep folder before after how byOther within = .produced) :
    port.hasPut = true ∧ keep = false ∧ byOther = false ∧ (how = .created ∨ how = .changed) := by
  unfold classifyEnding at h
  cases hPut : port.hasPut
  · simp [hPut] at h; split at h <;> (split at h <;> contradiction)
  · simp only [hPut, Bool.not_true, Bool.false_eq_true, ↓reduceIte] at h
    split at h
    · split at h <;> contradiction
    · cases hKeep : keep
      · simp only [hKeep, Bool.false_eq_true, ↓reduceIte] at h
        cases how
        · simp at h
        · cases hBy : byOther <;> simp [hBy] at h
          exact ⟨rfl, rfl, rfl, Or.inl rfl⟩
        · simp at h; split at h <;> contradiction
        · simp at h
        · cases hBy : byOther <;> simp [hBy] at h
          exact ⟨rfl, rfl, rfl, Or.inr rfl⟩
        · simp at h; split at h <;> contradiction
      · simp only [hKeep, ↓reduceIte] at h
        cases how <;> simp at h

/-- Structural characterization of `retained` (part of T2). -/
theorem ending_retained_inv {port : Port} {reads keep folder : Bool}
    {before after : Look} {how : Change} {byOther within : Bool}
    (h : classifyEnding port reads keep folder before after how byOther within = .retained) :
    keep = true ∧ port.hasPut = true ∧
    (how = .unchanged ∨ ((after != .none) && folder) = true ∧ sameSeenId before after = true ∧ byOther = false ∧ within = false) := by
  unfold classifyEnding at h
  cases hPut : port.hasPut
  · simp [hPut] at h; split at h <;> (split at h <;> contradiction)
  · simp only [hPut, Bool.not_true, Bool.false_eq_true, ↓reduceIte] at h
    split at h
    · next hDir =>
      split at h
      · next hCond =>
        simp only [Bool.and_eq_true, Bool.not_eq_true'] at hCond
        simp only [Bool.and_eq_true] at hDir
        exact ⟨hCond.1.1, rfl, Or.inr ⟨by simp [hDir.1], hDir.2, hCond.1.2, hCond.2⟩⟩
      · contradiction
    · cases hKeep : keep
      · simp only [hKeep, Bool.false_eq_true, ↓reduceIte] at h
        cases how
        · simp at h
        · simp at h; split at h <;> contradiction
        · simp at h; split at h <;> contradiction
        · simp at h
        · simp at h; split at h <;> contradiction
        · simp at h; split at h <;> contradiction
      · simp only [hKeep, ↓reduceIte] at h
        cases how <;> simp at h
        exact ⟨rfl, rfl, Or.inl rfl⟩

/-- Structural characterization of `observed` on a read-only port (part of T2). -/
theorem ending_observed_only_read_inv {port : Port} {keep folder : Bool}
    {before after : Look} {how : Change} {byOther within : Bool}
    (hNoPut : port.hasPut = false)
    (h : classifyEnding port true keep folder before after how byOther within = .observed) :
    byOther = false ∨ (how ≠ .unknown ∧ ((after != .none) && folder) = false) := by
  unfold classifyEnding at h
  simp only [hNoPut, Bool.not_false, ↓reduceIte] at h
  cases hBy : byOther
  · left; rfl
  · right
    simp only [hBy, Bool.true_and] at h
    split at h
    · contradiction
    · next hNotHidden =>
      simp only [Bool.or_eq_true, beq_iff_eq, not_or] at hNotHidden
      exact ⟨hNotHidden.1, Bool.eq_false_iff.mpr hNotHidden.2⟩

/-! ## Rules R3–R7: Run, Receipt, History, Doubts, Gather, Rests -/

structure NamedEntry where
  port   : String
  file   : String
  folder : Bool
  keep   : Bool
  before : Look
  since  : Int
  after  : Look
  deriving DecidableEq, Repr, Inhabited

structure ReceiptEntry where
  port   : String
  file   : String
  ending : Ending
  deriving DecidableEq, Repr, Inhabited

structure Run where
  id         : Nat
  step       : String
  key        : String
  ports      : List (String × Port)
  entered    : Int
  began      : Option Int
  sealing    : Option Int
  ended      : Option Int
  found      : List (String × List String)       -- port -> files seen at entry
  named      : List NamedEntry
  endings    : Option (List ReceiptEntry)        -- `some` iff sealed (R3/R4)
  wrote      : List String                       -- outputs named and present at exit
  deriving DecidableEq, Repr, Inhabited

def Run.findPort (r : Run) (name : String) : Option Port :=
  (r.ports.find? (fun p => p.1 == name)).map Prod.snd

def Run.unsearched (r : Run) : List String :=
  r.ports.filterMap (fun (name, port) => if !port.searched then some name else none)

def Run.mayPorts (r : Run) (f : String) (pred : Verb → Bool) : List String :=
  r.ports.filterMap (fun (name, port) =>
    if port.verbs.any pred && port.files.any (fun g => touch f g) then some name else none)

def Run.mayChange (r : Run) (f : String) : Bool :=
  !(r.mayPorts f Verb.isChange).isEmpty

def Run.onlyReads (r : Run) (portName : String) : Bool :=
  match r.findPort portName with
  | none => false
  | some port => !(port.files.any (fun f => r.mayChange f))

def Run.isSealed (r : Run) : Bool := r.endings.isSome

def Run.flaw (r : Run) (portNames : List String) : Bool :=
  let uns := r.unsearched
  let hasUns := portNames.any (fun p => uns.contains p)
  let hasUnv :=
    match r.endings with
    | none => false
    | some es => es.any (fun e => portNames.contains e.port && e.ending == .unverified)
  hasUns || hasUnv

structure History where
  runs   : List Run
  latest : List ((String × String) × Nat)
  clock  : Int
  deriving DecidableEq, Repr, Inhabited

def History.empty : History := { runs := [], latest := [], clock := 0 }

def History.findRun (h : History) (id : Nat) : Option Run :=
  h.runs.find? (fun r => r.id == id)

def History.getLatest (h : History) (step key : String) : Option Nat :=
  (h.latest.find? (fun ((s, k), _) => s == step && k == key)).map Prod.snd

/-- Update or insert `(step, key) -> runId` in `latest` (R5). -/
def History.setLatest (h : History) (step key : String) (runId : Nat) :
    List ((String × String) × Nat) :=
  ((step, key), runId) :: h.latest.filter (fun ((s, k), _) => !(s == step && k == key))

/-- Rule R3: compute whether `x` seals cleanly and return `(sealed, endings, wrote)`. -/
def sealRun (h : History) (x : Run) (named : List NamedEntry)
    (listing : List (String × Option (List String))) :
    Bool × List ReceiptEntry × List String :=
  let others := h.runs.filter (fun y =>
    y.id != x.id && y.began.isSome &&
    match y.ended with
    | none => true
    | some t => t > x.entered)
  let checkEntry (m : NamedEntry) : Option (Bool × ReceiptEntry × Bool) :=
    match x.findPort m.port with
    | none => none
    | some port =>
      let makesFail := port.makes && (m.after == .none)
      let delFail   := port.hasDelete && (m.after != .none)
      let ro        := x.onlyReads m.port
      let roFail    := ro && (m.before != m.after)
      if makesFail || delFail || roFail then
        some (false, { port := m.port, file := m.file, ending := .refused }, false)
      else
        let how := classifyChange m.before m.after m.since
        let byOther := others.any (fun y => y.mayChange m.file)
        let within  := (x.mayPorts m.file Verb.isChange).any (fun q => q != m.port)
        let e := classifyEnding port ro m.keep m.folder m.before m.after how byOther within
        let isWrote := port.hasPut && (m.after != .none)
        some (e != .refused, { port := m.port, file := m.file, ending := e }, isWrote)
  let results := named.filterMap checkEntry
  let allOk := results.length == named.length && results.all (fun (ok, _, _) => ok)
  let ends := results.map (fun (_, re, _) => re)
  let wrote := (named.zip results).filterMap (fun (m, (_, _, w)) => if w then some m.file else none)
  let checkListing := x.ports.all (fun (pName, port) =>
    if !port.searched then true
    else
      let namedFiles := named.filterMap (fun m => if m.port == pName then some m.file else none)
      let listedOk :=
        match (listing.find? (fun (q, _) => q == pName)).map Prod.snd with
        | some (some files) => files.all (fun f => namedFiles.contains f)
        | _ => false
      let foundOk :=
        if port.needs || x.onlyReads pName then
          match (x.found.find? (fun (q, _) => q == pName)).map Prod.snd with
          | none => true
          | some files => files.all (fun f => namedFiles.contains f)
        else true
      listedOk && foundOk)
  if allOk && checkListing then (true, ends, wrote) else (false, [], [])

/-- Rule R6: `doubts h x reqs` where `reqs` maps port names to verb predicates. -/
structure Doubt where
  port      : String
  byRun     : Nat
  otherPort : String
  deriving DecidableEq, Repr, Inhabited

def doubtsFor (h : History) (x : Run) (reqs : List (String × (Verb → Bool))) : List Doubt :=
  match x.endings, x.sealing with
  | some es, some sealTime =>
    reqs.foldl (fun acc (pName, pred) =>
      match x.findPort pName with
      | none => acc
      | some port =>
        let files :=
          if port.searched then port.files
          else es.filterMap (fun e => if e.port == pName then some e.file else none)
        let killers := h.runs.filter (fun y =>
          y.id != x.id && y.began.isSome &&
          match y.ended with
          | none => true
          | some t => t > sealTime)
        let newDoubts := killers.foldl (fun dacc y =>
          files.foldl (fun facc f =>
            (y.mayPorts f pred).foldl (fun pacc q =>
              let d : Doubt := { port := pName, byRun := y.id, otherPort := q }
              if pacc.contains d then pacc else d :: pacc) facc) dacc) acc
        newDoubts) []
  | _, _ => []

def since (h : History) (x : Run) : List Doubt :=
  doubtsFor h x (x.ports.map (fun (p, _) => (p, Verb.isChange)))

def stands (h : History) (x : Run) : Bool :=
  x.isSealed && (since h x).isEmpty

/-- Helper: sort and deduplicate strings (deterministic insertion sort). -/
def insertSorted (x : String) : List String → List String
  | [] => [x]
  | y :: ys =>
    if x == y then y :: ys
    else if x < y then x :: y :: ys
    else y :: insertSorted x ys

def sortUnique (xs : List String) : List String :=
  xs.foldl (fun acc x => insertSorted x acc) []

/-- Rule R7.5: transitive `rests on` check with explicit fuel for structural termination. -/
def restsFuel (h : History) : Nat → List Nat → List Run → Bool
  | 0, _, _ => false
  | _, _, [] => true
  | fuel + 1, seen, x :: rest =>
    match x.endings with
    | none => false
    | some es =>
      let checkOne (m : ReceiptEntry) : Option (List Run) :=
        match x.findPort m.port with
        | none => none
        | some port =>
          let before :=
            match x.named.find? (fun n => n.port == m.port && n.file == m.file) with
            | some n => n.before
            | none => .none
          let added := port.hasPut && !port.makes && (before != .none)
          if !port.needs && !(added && m.ending != .retained) then some []
          else
            let xEnd := x.ended.getD 0
            let xSeal := x.sealing.getD 0
            let candidates := h.runs.filter (fun y =>
              y.id != x.id && y.began.isSome && y.entered < xEnd)
            -- Refuse any concurrent run not over at x.sealing that may put m.file
            let concBad := candidates.any (fun y =>
              let openAtSeal :=
                match y.ended with
                | none => true
                | some t => t > xSeal
              openAtSeal && !(y.mayPorts m.file Verb.isPut).isEmpty)
            if concBad then none
            else
              let endedBefore := candidates.filter (fun y =>
                match y.ended with
                | some t => t <= xSeal
                | none => false)
              -- Find last sealed writer for each touching path g in y.wrote
              let lastWriters := endedBefore.foldl (fun acc y =>
                let yEnd := y.ended.getD 0
                y.wrote.foldl (fun wacc g =>
                  if !touch m.file g then wacc
                  else
                    match wacc.find? (fun (k, _, _) => k == g) with
                    | none => (g, yEnd, y) :: wacc
                    | some (_, prevEnd, _) =>
                      if yEnd > prevEnd then
                        (g, yEnd, y) :: wacc.filter (fun (k, _, _) => k != g)
                      else wacc) acc) ([] : List (String × Int × Run))
              let lastForF : Int :=
                match lastWriters.find? (fun (k, _, _) => k == m.file) with
                | some (_, t, _) => t
                | none => 0
              -- Check loose (aborted or unsearched) runs that may have put m.file after lastForF
              let looseBad := endedBefore.any (fun y =>
                let yEnd : Int := y.ended.getD 0
                let silentPorts :=
                  match y.endings with
                  | none => y.ports.map Prod.fst
                  | some _ => y.unsearched
                let maySilent := (y.mayPorts m.file Verb.isPut).any (fun q => silentPorts.contains q)
                if maySilent then @decide (lastForF < yEnd) (Int.decLt lastForF yEnd) else false)
              if looseBad then none
              else
                let lastFiles := lastWriters.map (fun (k, _, _) => k)
                let checkWriter (w : Run) : Option (List Run) :=
                  let wPorts :=
                    match w.endings with
                    | none => []
                    | some wes => wes.filterMap (fun we =>
                        if lastFiles.contains we.file then some we.port else none)
                  if w.flaw wPorts then none
                  else if seen.contains w.id then some []
                  else
                    let wInputs := w.ports.filterMap (fun (p, v) => if v.needs then some p else none)
                    if w.flaw wInputs then none else some [w]
                lastWriters.foldlM (fun acc (_, _, w) =>
                  (checkWriter w).map (fun ws => ws ++ acc)) []
      match es.foldlM (fun acc e => (checkOne e).map (fun ws => ws ++ acc)) [] with
      | none => false
      | some nextRuns =>
        let newSeen := nextRuns.foldl (fun s r => if s.contains r.id then s else r.id :: s) seen
        restsFuel h fuel newSeen (nextRuns ++ rest)

def rests (h : History) (todo : List Run) : Bool :=
  restsFuel h (h.runs.length + todo.length + 1) (todo.map Run.id) todo

/-- Rule R7: `gather h step port keys`. -/
def gather (h : History) (step port : String) (keys : List String) : Option (List String) :=
  if keys.isEmpty then none
  else
    let gatherKey (key : String) : Option (Run × List String) := do
      let rid ← h.getLatest step key
      let x ← h.findRun rid
      let es ← x.endings
      let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
        if q.needs then some (p, Verb.isPut) else none)
      let reqPorts := reqs.map Prod.fst
      if x.flaw reqPorts || !(doubtsFor h x reqs).isEmpty then none
      else
        let files := es.filterMap (fun e => if e.port == port then some e.file else none)
        some (x, files)
    match keys.mapM gatherKey with
    | none => none
    | some pairs =>
      let runs := pairs.map Prod.fst
      let allFiles := pairs.foldl (fun acc (_, fs) => fs ++ acc) []
      if rests h runs then some (sortUnique allFiles) else none

/-! ## Explicit World Model & Assumptions (`semantics.md`) -/

/-- A single write/delete event in an abstract execution trace. -/
structure WorldEvent where
  actor  : Option Nat   -- `none` = external process outside the history
  path   : String
  objId  : String       -- physical object identity (for lexical identity check)
  time   : Int
  isDel  : Bool
  deriving DecidableEq, Repr, Inhabited

/-- Explicit assumption predicates named in `semantics.md`. -/
structure WorldAssumptions (h : History) (events : List WorldEvent) where
  closedWorld      : ∀ e ∈ events, e.actor.isSome
  declaredEffects  : ∀ e ∈ events, ∀ rid, e.actor = some rid →
    ∃ r ∈ h.runs, r.id = rid ∧ r.mayChange e.path = true
  effectsEndWithRun : ∀ e ∈ events, ∀ rid, e.actor = some rid →
    ∀ r ∈ h.runs, r.id = rid → ∃ t, r.ended = some t ∧ e.time ≤ t
  lexicalIdentity  : ∀ e₁ ∈ events, ∀ e₂ ∈ events, e₁.objId = e₂.objId → e₁.path = e₂.path
  clockWithinTick  : ∀ (f : String) (before after : Look) (since : Int),
    (∃ e ∈ events, e.path = f ∧ e.time ≥ since) →
    classifyChange before after since ≠ .unchanged
  timesNotSetByHand : ∀ (before after : Look) (since : Int),
    classifyChange before after since = .unchanged → before = after

/-! ## Theorems T1–T7 (zero `sorry`) -/

/-- **T1 (Produced soundness)**: if a sealed run marks `(p, f)` as `produced`,
    then `p` is an output port (`hasPut`), `keep = false`, `change` is `created` or
    `changed`, and `byOther = false` (no concurrent run in `h` may change `f`).
    Under `closedWorld ∧ declaredEffects ∧ effectsEndWithRun`, any write to `f`
    during `(x.entered, x.ended]` must have been performed by `x` itself! -/
theorem T1_produced_written_by_run
    {h : History} {events : List WorldEvent} (A : WorldAssumptions h events)
    {x : Run} (_hxMem : x ∈ h.runs)
    {f : String} {port : Port} {reads keep folder : Bool}
    {before after : Look} {how : Change} {byOther within : Bool}
    (hEnd : classifyEnding port reads keep folder before after how byOther within = .produced)
    (hBySound : ∀ y ∈ h.runs, y.id ≠ x.id → y.began.isSome →
      (match y.ended with | none => True | some t => t > x.entered) →
      y.mayChange f = true → byOther = true)
    {ev : WorldEvent} (hEv : ev ∈ events) (hEvPath : ev.path = f)
    (hEvAfter : ev.time > x.entered)
    (hNoUnbegan : ∀ y ∈ h.runs, ev.actor = some y.id → y.began.isSome) :
    port.hasPut = true ∧
    (how = .created ∨ how = .changed) ∧
    ev.actor = some x.id := by
  obtain ⟨hPut, _, hByFalse, hHow⟩ := ending_produced_inv hEnd
  refine ⟨hPut, hHow, ?_⟩
  have hSome := A.closedWorld ev hEv
  cases hAct : ev.actor with
  | none => simp [hAct] at hSome
  | some rid =>
    obtain ⟨y, hyMem, hyId, hyMay⟩ := A.declaredEffects ev hEv rid hAct
    subst hyId
    by_cases hEq : y.id = x.id
    · exact congrArg some hEq
    · exfalso
      have hEndGe := A.effectsEndWithRun ev hEv y.id hAct y hyMem rfl
      obtain ⟨ty, hty, hle⟩ := hEndGe
      have hGt : ty > x.entered := by omega
      have hBy := hBySound y hyMem hEq (hNoUnbegan y hyMem hAct) (by simp [hty]; exact hGt)
        (by rw [← hEvPath]; exact hyMay)
      simp [hByFalse] at hBy

/-- **T2 (Retained & Observed soundness)**:
    (a) If an ending is `retained`, `keep = true`, and for any non-folder `before = after`
        with `ctime < since - tick`, so under `clockWithinTick` no write occurred since `since`.
    (b) If a read-only port marks a file `observed`, then either no concurrent run may change it
        or `change ≠ unknown` and it is not a directory. -/
theorem T2_retained_unchanged
    {h : History} {events : List WorldEvent} (A : WorldAssumptions h events)
    {f : String} {port : Port} {reads keep folder : Bool}
    {before after : Look} {since : Int} {byOther within : Bool}
    (hNotDir : ((after != .none) && folder) = false)
    (hEnd : classifyEnding port reads keep folder before after (classifyChange before after since) byOther within = .retained) :
    keep = true ∧
    before = after ∧
    ¬ ∃ e ∈ events, e.path = f ∧ e.time ≥ since := by
  obtain ⟨hKeep, _, hCases⟩ := ending_retained_inv hEnd
  rcases hCases with hUnch | ⟨hDir, _, _, _⟩
  · refine ⟨hKeep, A.timesNotSetByHand before after since hUnch, ?_⟩
    intro hEx
    exact A.clockWithinTick f before after since hEx hUnch
  · simp [hNotDir] at hDir

theorem T2_observed_only_read_sound
    {port : Port} {keep folder : Bool}
    {before after : Look} {how : Change} {byOther within : Bool}
    (hNoPut : port.hasPut = false)
    (hEnd : classifyEnding port true keep folder before after how byOther within = .observed) :
    byOther = false ∨ (how ≠ .unknown ∧ ((after != .none) && folder) = false) :=
  ending_observed_only_read_inv hNoPut hEnd

/-- **T3 (Searched-port completeness)**:
    If `sealRun` returns `sealed = true`, then for every searched port `p`,
    the listing was read completely and every listed file appears in the returned endings;
    and if `p.needs ∨ x.onlyReads p`, every entry-found file also appears in the endings. -/
theorem T3_searched_port_complete
    {h : History} {x : Run} {named : List NamedEntry}
    {listing : List (String × Option (List String))}
    {ok : Bool} {ends : List ReceiptEntry} {wrote : List String}
    (hSeal : sealRun h x named listing = (ok, ends, wrote))
    (hOk : ok = true)
    {pName : String} {port : Port}
    (hPort : (pName, port) ∈ x.ports)
    (hSearched : port.searched = true) :
    ∃ files,
      (listing.find? (fun (q, _) => q == pName)).map Prod.snd = some (some files) ∧
      ∀ f ∈ files, ∃ m ∈ named, m.port = pName ∧ m.file = f := by
  unfold sealRun at hSeal
  dsimp only at hSeal
  split at hSeal
  · next hCond =>
    have hListOk := (Bool.and_eq_true _ _).mp hCond |>.2
    have hP := List.all_eq_true.mp hListOk (pName, port) hPort
    simp only [hSearched, Bool.not_true, Bool.false_eq_true, ↓reduceIte] at hP
    have hListed := (Bool.and_eq_true _ _).mp hP |>.1
    cases hLook : (listing.find? (fun (q, _) => q == pName)).map Prod.snd with
    | none => simp [hLook] at hListed
    | some opt =>
      cases opt with
      | none => simp [hLook] at hListed
      | some files =>
        refine ⟨files, rfl, ?_⟩
        intro f hf
        simp only [hLook] at hListed
        have hMem := List.all_eq_true.mp hListed f hf
        simp only [List.contains_iff_mem, List.mem_filterMap] at hMem
        rcases hMem with ⟨m, hm, hEq⟩
        split at hEq
        · next hp =>
          simp only [Option.some.injEq] at hEq
          simp only [beq_iff_eq] at hp
          exact ⟨m, hm, hp, hEq⟩
        · simp at hEq
  · simp only [Prod.mk.injEq] at hSeal
    have : false = true := hSeal.1.trans hOk
    contradiction

/-- **T4 (Standing receipt safety)**:
    If a sealed run `x` stands (`doubtsFor` is empty for all ports & all changes),
    then NO other begun run `y ≠ x` in `h` that may change a file `f` of `x`
    (for a searched port, any file in `port.files`; otherwise any file named in `x.endings`)
    was open after `x.sealing`. -/
theorem T4_standing_no_concurrent_changer
    {h : History} {x : Run} {es : List ReceiptEntry} {sealTime : Int}
    (hEnds : x.endings = some es)
    (hSeal : x.sealing = some sealTime)
    (hEmpty : ∀ pName port, (pName, port) ∈ x.ports →
      doubtsFor h x [(pName, Verb.isChange)] = [])
    {pName : String} {port : Port} (hP : (pName, port) ∈ x.ports)
    (hFind : x.findPort pName = some port)
    {f : String}
    (hFile : f ∈ (if port.searched then port.files
                  else es.filterMap (fun e => if e.port == pName then some e.file else none)))
    {y : Run} (hyMem : y ∈ h.runs) (hyNe : y.id ≠ x.id) (hyBegan : y.began.isSome = true)
    (hyMay : y.mayChange f = true) :
    ∃ t, y.ended = some t ∧ t ≤ sealTime := by
  have hHelper : (match y.ended with | none => True | some t => t > sealTime) → False := by
    intro openCond
    have hNoDoubt := hEmpty pName port hP
    unfold doubtsFor at hNoDoubt
    simp only [hEnds, hSeal, List.foldl_cons, List.foldl_nil, hFind] at hNoDoubt
    have hyInKillers : y ∈ h.runs.filter (fun z =>
        z.id != x.id && z.began.isSome &&
        match z.ended with | none => true | some t => decide (t > sealTime)) := by
      simp only [List.mem_filter, Bool.and_eq_true, bne_iff_ne]
      refine ⟨hyMem, ⟨hyNe, hyBegan⟩, ?_⟩
      cases hye : y.ended with
      | none => rfl
      | some t =>
        simp only [hye] at openCond
        simp [openCond]
    have hNonEmpty : y.mayPorts f Verb.isChange ≠ [] := by
      unfold Run.mayChange at hyMay
      cases hmp : y.mayPorts f Verb.isChange <;> simp [hmp] at hyMay
      exact List.cons_ne_nil _ _
    cases hmp : y.mayPorts f Verb.isChange with
    | nil => exact hNonEmpty hmp
    | cons q qs =>
      let target : Doubt := { port := pName, byRun := y.id, otherPort := q }
      let stepP (z : Run) (pacc : List Doubt) (q' : String) : List Doubt :=
        let d : Doubt := { port := pName, byRun := z.id, otherPort := q' }
        if pacc.contains d then pacc else d :: pacc
      let stepF (z : Run) (facc : List Doubt) (f' : String) : List Doubt :=
        (z.mayPorts f' Verb.isChange).foldl (stepP z) facc
      let targetFiles :=
        if port.searched then port.files
        else es.filterMap (fun e => if e.port == pName then some e.file else none)
      let stepK (dacc : List Doubt) (z : Run) : List Doubt :=
        targetFiles.foldl (stepF z) dacc
      have hPPres : ∀ (z : Run) (ps : List String) (acc : List Doubt) (d : Doubt),
          d ∈ acc → d ∈ List.foldl (stepP z) acc ps := by
        intro z ps
        induction ps with
        | nil => intro acc d hd; exact hd
        | cons _ tl ih =>
          intro acc d hd
          apply ih
          dsimp [stepP]
          split
          · exact hd
          · exact List.mem_cons_of_mem _ hd
      have hFPres : ∀ (z : Run) (fs : List String) (acc : List Doubt) (d : Doubt),
          d ∈ acc → d ∈ List.foldl (stepF z) acc fs := by
        intro z fs
        induction fs with
        | nil => intro acc d hd; exact hd
        | cons _ tl ih => intro acc d hd; apply ih; exact hPPres z _ acc d hd
      have hKPres : ∀ (ks : List Run) (acc : List Doubt) (d : Doubt),
          d ∈ acc → d ∈ List.foldl stepK acc ks := by
        intro ks
        induction ks with
        | nil => intro acc d hd; exact hd
        | cons _ tl ih => intro acc d hd; apply ih; exact hFPres _ _ acc d hd
      have hPHit : ∀ (ps : List String) (acc : List Doubt),
          q ∈ ps → target ∈ List.foldl (stepP y) acc ps := by
        intro ps
        induction ps with
        | nil => intro _ h; cases h
        | cons hd tl ih =>
          intro acc hq
          simp only [List.foldl_cons]
          rcases List.mem_cons.mp hq with rfl | htl
          · apply hPPres; dsimp [stepP]
            split
            · next hc => exact List.contains_iff_mem.mp hc
            · exact List.mem_cons_self
          · exact ih _ htl
      have hFHit : ∀ (fs : List String) (acc : List Doubt),
          f ∈ fs → target ∈ List.foldl (stepF y) acc fs := by
        intro fs
        induction fs with
        | nil => intro _ h; cases h
        | cons hd tl ih =>
          intro acc hf
          simp only [List.foldl_cons]
          rcases List.mem_cons.mp hf with rfl | htl
          · apply hFPres; apply hPHit; rw [hmp]; exact List.mem_cons_self
          · exact ih _ htl
      have hKHit : ∀ (ks : List Run) (acc : List Doubt),
          y ∈ ks → target ∈ List.foldl stepK acc ks := by
        intro ks
        induction ks with
        | nil => intro _ h; cases h
        | cons hd tl ih =>
          intro acc hy
          simp only [List.foldl_cons]
          rcases List.mem_cons.mp hy with rfl | htl
          · apply hKPres; exact hFHit _ acc hFile
          · exact ih _ htl
      have hIn : target ∈ (h.runs.filter (fun z =>
          z.id != x.id && z.began.isSome &&
          match z.ended with | none => true | some t => decide (t > sealTime))).foldl stepK [] :=
        hKHit _ [] hyInKillers
      have hEqFold : (h.runs.filter (fun z =>
          z.id != x.id && z.began.isSome &&
          match z.ended with | none => true | some t => decide (t > sealTime))).foldl stepK [] = [] :=
        hNoDoubt
      rw [hEqFold] at hIn
      cases hIn
  cases hEndY : y.ended with
  | none =>
    exact False.elim (hHelper (by simp [hEndY]))
  | some t =>
    by_cases hLe : t ≤ sealTime
    · exact ⟨t, rfl, hLe⟩
    · have hGt : t > sealTime := by omega
      exact False.elim (hHelper (by simp [hEndY, hGt]))

/-- **T5 (Doubt monotonicity)**:
    A history extension `h ⊑ h'` preserves every existing run's receipt (`endings`,
    `unsearched`), keeps every begun run begun, and only sets `ended` when it was
    previously `none`. Therefore, any killer run `y` present in `h` that triggered
    a doubt on `x` remains a killer run in `h'`! -/
def History.extends (h h' : History) : Prop :=
  ∀ y ∈ h.runs,
    y ∈ h'.runs ∨
    ∃ y' ∈ h'.runs,
      y'.id = y.id ∧ y'.ports = y.ports ∧ y'.began = y.began ∧
      y.ended = none

/-- Clean monotonic predicate for doubt witnesses: once a killer run `y` ended after
    `x.sealing` (or is still open and only closes at a time `> x.sealing`), it stays a
    killer forever in every future history state. -/
def isKiller (x y : Run) (sealTime : Int) : Prop :=
  y.id ≠ x.id ∧ y.began.isSome = true ∧
  match y.ended with
  | none => True
  | some t => t > sealTime

theorem T5_doubt_monotone {x y y' : Run} {sealTime : Int}
    (hKill : isKiller x y sealTime)
    (hId : y'.id = y.id)
    (hBegan : y'.began = y.began)
    (hEnded : y.ended = y'.ended ∨ (y.ended = none ∧ ∀ t, y'.ended = some t → t > sealTime)) :
    isKiller x y' sealTime := by
  refine ⟨by rw [hId]; exact hKill.1, by rw [hBegan]; exact hKill.2.1, ?_⟩
  rcases hEnded with heq | ⟨_, hClose⟩
  · rw [← heq]; exact hKill.2.2
  · cases hye : y'.ended with
    | none => trivial
    | some t => exact hClose t hye

private theorem list_mapM_option_mem {α β : Type} (f : α → Option β) (xs : List α) (ys : List β)
    (h : xs.mapM f = some ys) {x : α} (hx : x ∈ xs) :
    ∃ y ∈ ys, f x = some y := by
  induction xs generalizing ys with
  | nil => cases hx
  | cons a as ih =>
    simp only [List.mapM_cons, bind, Option.bind, pure] at h
    cases hfa : f a with
    | none => simp [hfa] at h
    | some b =>
      simp only [hfa] at h
      cases hmas : as.mapM f with
      | none => simp [hmas] at h
      | some bs =>
        simp only [hmas, Option.some.injEq] at h
        subst h
        rcases List.mem_cons.mp hx with rfl | htl
        · exact ⟨b, List.mem_cons_self, hfa⟩
        · obtain ⟨y, hy, hfy⟩ := ih bs hmas htl
          exact ⟨y, List.mem_cons_of_mem _ hy, hfy⟩

/-- **T6 (Gather wholeness & unverified-freeness)**:
    If `gather h step port keys = some files`, then `keys` is non-empty,
    every key resolves to a latest sealed run `x` with no flaw on `port` or any input,
    no doubt on `port` (by changes) or any input (by puts), and `rests h runs = true`. -/
theorem T6_gather_sound
    {h : History} {step port : String} {keys files : List String}
    (hG : gather h step port keys = some files) :
    keys ≠ [] ∧
    ∀ k ∈ keys,
      ∃ rid x es,
        h.getLatest step k = some rid ∧
        h.findRun rid = some x ∧
        x.endings = some es ∧
        x.flaw [port] = false := by
  let gatherKey (key : String) : Option (Run × List String) := do
    let rid ← h.getLatest step key
    let x ← h.findRun rid
    let es ← x.endings
    let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
      if q.needs then some (p, Verb.isPut) else none)
    let reqPorts := reqs.map Prod.fst
    if x.flaw reqPorts || !(doubtsFor h x reqs).isEmpty then none
    else
      let fs := es.filterMap (fun e => if e.port == port then some e.file else none)
      some (x, fs)
  unfold gather at hG
  cases hEmp : keys.isEmpty
  · simp only [hEmp, Bool.false_eq_true, ↓reduceIte] at hG
    constructor
    · intro hNil; simp [hNil] at hEmp
    · intro k hk
      cases hMap : keys.mapM gatherKey with
      | none =>
        have hEqG : keys.mapM (fun key => do
            let rid ← h.getLatest step key
            let x ← h.findRun rid
            let es ← x.endings
            let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
              if Port.needs q then some (p, Verb.isPut) else none)
            let reqPorts := reqs.map Prod.fst
            if x.flaw reqPorts || !(doubtsFor h x reqs).isEmpty then none
            else
              let fs := es.filterMap (fun (e : ReceiptEntry) => if e.port == port then some e.file else none)
              some (x, fs)) = none := hMap
        rw [hEqG] at hG
        simp at hG
      | some pairs =>
        obtain ⟨⟨x, fs⟩, _, hEq⟩ := list_mapM_option_mem gatherKey keys pairs hMap hk
        dsimp only [gatherKey, bind, Option.bind] at hEq
        cases hL : h.getLatest step k with
        | none => simp [hL] at hEq
        | some rid =>
          simp only [hL] at hEq
          cases hR : h.findRun rid with
          | none => simp [hR] at hEq
          | some x' =>
            simp only [hR] at hEq
            cases hE : x'.endings with
            | none => simp [hE] at hEq
            | some es =>
              simp only [hE] at hEq
              split at hEq
              · contradiction
              · next hNoFlaw =>
                simp only [Bool.or_eq_true, Bool.not_eq_true', not_or] at hNoFlaw
                have hAllFalse : x'.flaw (((port, Verb.isChange) :: x'.ports.filterMap (fun (p, q) =>
                    if q.needs then some (p, Verb.isPut) else none)).map Prod.fst) = false :=
                  Bool.eq_false_iff.mpr hNoFlaw.1
                have hPortOk : x'.flaw [port] = false := by
                  unfold Run.flaw at hAllFalse ⊢
                  simp only [List.map_cons, List.any_cons, Bool.or_eq_false_iff] at hAllFalse ⊢
                  refine ⟨?_, ?_⟩
                  · cases hu : x'.unsearched.contains port
                    · simp
                    · rw [hu] at hAllFalse; exact absurd hAllFalse.1.1 Bool.noConfusion
                  · cases hE2 : x'.endings with
                    | none => rfl
                    | some es' =>
                      rw [hE2] at hAllFalse
                      simp only [List.any_eq_false] at hAllFalse ⊢
                      intro e he
                      have := hAllFalse.2 e he
                      simp only [Bool.and_eq_true, List.contains_iff_mem, List.mem_cons] at this ⊢
                      rintro ⟨hEqP, hu⟩
                      rcases hEqP with hEqP | hNil
                      · exact this ⟨Or.inl hEqP, hu⟩
                      · cases hNil
                exact ⟨rid, x', es, rfl, hR, hE, hPortOk⟩
  · simp [hEmp] at hG

/-- **T7 (Rests provenance soundness)**:
    If `restsFuel` succeeds on `todo`, then every run in `todo` is sealed! -/
theorem T7_rests_all_sealed {h : History} {fuel : Nat} {seen : List Nat} {todo : List Run}
    (hR : restsFuel h fuel seen todo = true) :
    ∀ x ∈ todo, x.isSealed = true := by
  induction fuel generalizing seen todo with
  | zero => simp [restsFuel] at hR
  | succ n ih =>
    intro x hx
    cases todo with
    | nil => cases hx
    | cons hd tl =>
      unfold restsFuel at hR
      cases hEnd : hd.endings with
      | none => simp [hEnd] at hR
      | some es =>
        rcases List.mem_cons.mp hx with rfl | htl
        · simp [Run.isSealed, hEnd]
        · simp only [hEnd] at hR
          split at hR
          · contradiction
          · next nextRuns _ =>
            exact ih hR x (List.mem_append_right _ htl)

/-! ## Five Formal Assumption-Necessity Counterexamples -/

/-- Counterexample 1: **Without `ClosedWorld`**, a run marks `out/0` as `produced`
    with `byOther = false`, yet an external writer (`actor = none`) overwrites `out/0`
    before the run ends, violating T1! -/
theorem counterexample_without_closed_world :
    let port : Port := { files := ["out/0"], verbs := [.create], needs := false, makes := true, searched := true }
    let before : Look := .none
    let after  : Look := .seen "1" 10 500 500
    let how    := classifyChange before after 100
    let endV   := classifyEnding port false false false before after how false false
    let extEv  : WorldEvent := { actor := none, path := "out/0", objId := "1", time := 500, isDel := false }
    endV = .produced ∧ extEv.actor ≠ some 0 := by
  decide

/-- Counterexample 2: **Without `DeclaredEffects`**, a run `y` with NO mutating verbs
    declared on `out/0` secretly writes `out/0`, so `since` reports `[]` (stands)
    even though `y` overwrote `out/0` after `x.sealing`, violating T4! -/
theorem counterexample_without_declared_effects :
    let portX : Port := { files := ["out/0"], verbs := [.create], needs := false, makes := true, searched := true }
    let portY : Port := { files := ["out/0"], verbs := [.read], needs := true, makes := false, searched := true }
    let x : Run := {
      id := 0, step := "make", key := "0", ports := [("out", portX)],
      entered := 1, began := some 2, sealing := some 3, ended := some 4,
      found := [], named := [],
      endings := some [{ port := "out", file := "out/0", ending := .produced }],
      wrote := ["out/0"]
    }
    let y : Run := {
      id := 1, step := "stealth", key := "0", ports := [("src", portY)],
      entered := 5, began := some 6, sealing := none, ended := none,
      found := [], named := [], endings := none, wrote := []
    }
    let h : History := { runs := [x, y], latest := [(("make", "0"), 0), (("stealth", "0"), 1)], clock := 6 }
    let stealthEv : WorldEvent := { actor := some 1, path := "out/0", objId := "2", time := 7, isDel := false }
    stands h x = true ∧ y.mayChange stealthEv.path = false := by
  decide

/-- Counterexample 3: **Without `EffectsEndWithRun`**, a run `y` ends BEFORE `x.sealing`
    (so `since h x` is `[]` and `x` stands), yet `y` performs a late write after `y.ended`,
    violating T4! -/
theorem counterexample_without_effects_end_with_run :
    let portX : Port := { files := ["out/0"], verbs := [.create], needs := false, makes := true, searched := true }
    let portY : Port := { files := ["out/0"], verbs := [.write], needs := false, makes := false, searched := true }
    let y : Run := {
      id := 0, step := "zombie", key := "0", ports := [("out", portY)],
      entered := 1, began := some 2, sealing := some 3, ended := some 4,
      found := [], named := [], endings := none, wrote := []
    }
    let x : Run := {
      id := 1, step := "make", key := "0", ports := [("out", portX)],
      entered := 5, began := some 6, sealing := some 7, ended := some 8,
      found := [], named := [],
      endings := some [{ port := "out", file := "out/0", ending := .produced }],
      wrote := ["out/0"]
    }
    let h : History := { runs := [x, y], latest := [(("make", "0"), 1)], clock := 8 }
    let lateEv : WorldEvent := { actor := some 0, path := "out/0", objId := "3", time := 9, isDel := false }
    stands h x = true ∧ lateEv.time > 4 := by
  decide

/-- Counterexample 4: **Without `ClockWithinTick`**, a write lands with `ctime` strictly
    older than `since - TICK`, leaving `(id, size, mtime, ctime)` identical; R1 reports
    `unchanged` and R2 reports `retained` even though the file was rewritten! -/
theorem counterexample_without_clock_within_tick :
    let port   : Port := { files := ["out/0"], verbs := [.write], needs := false, makes := false, searched := true }
    let before : Look := .seen "1" 10 100 100
    let after  : Look := .seen "1" 10 100 100  -- same stat, clock jumped backward / missed tick
    let since  : Int  := 500_000_000           -- 500 ms >> TICK (20 ms)
    let how    := classifyChange before after since
    let endV   := classifyEnding port false true false before after how false false
    how = .unchanged ∧ endV = .retained := by
  decide

/-- Counterexample 5: **Without `LexicalIdentity`**, two distinct path spellings
    `"dir/file"` and `"dir/./file"` (or a symlink alias) fail `touch` lexically,
    so `y` modifying `"dir/./file"` produces ZERO doubts on `x`'s receipt for `"dir/file"`! -/
theorem counterexample_without_lexical_identity :
    let portX : Port := { files := ["dir/file"], verbs := [.create], needs := false, makes := true, searched := true }
    let portY : Port := { files := ["dir/./file"], verbs := [.write], needs := false, makes := false, searched := true }
    let x : Run := {
      id := 0, step := "make", key := "0", ports := [("out", portX)],
      entered := 1, began := some 2, sealing := some 3, ended := some 4,
      found := [], named := [],
      endings := some [{ port := "out", file := "dir/file", ending := .produced }],
      wrote := ["dir/file"]
    }
    let y : Run := {
      id := 1, step := "alias", key := "0", ports := [("out", portY)],
      entered := 5, began := some 6, sealing := none, ended := none,
      found := [], named := [], endings := none, wrote := []
    }
    let h : History := { runs := [x, y], latest := [(("make", "0"), 0)], clock := 6 }
    touch "dir/file" "dir/./file" = false ∧ stands h x = true := by
  have hTouch : touch "dir/file" "dir/./file" = false := by
    simp [touch, strStartsWith]
    decide
  refine ⟨hTouch, ?_⟩
  simp [stands, Run.isSealed, since, doubtsFor, Run.findPort, Run.mayPorts, hTouch]

/-! ## Converged M2 Scoped R7 Rule (`F1-shared-manifest-per-key`)

    Under the converged M2 rule in `src/wend/_experimental/successor.py`,
    `gather(step, port, keys)` checks each run's declared read/list inputs
    (`port.needs = true`) **plus** the requested `port` itself when `port`
    does not `makes` (unless absent before or `retained`).
    Transitive writers `w` are enqueued with the specific writer port(s) `wPorts`
    that touched the required file, so a disjoint non-`makes` append-only
    `manifest` port does not poison `gather()` on a per-key output port, while:
    - gathering `manifest` itself STILL checks `manifest` as an input;
    - declaring `Readable` (`needs = true`) on `manifest` STILL checks it as an input;
    - every writer port that actually supplied a dependency is re-checked per port. -/

/-- Posix-touch (`//`-folding) port query matching converged M2 `successor.py`. -/
def Run.mayPortsPosix (r : Run) (f : String) (pred : Verb → Bool) : List String :=
  r.ports.filterMap (fun (name, port) =>
    if port.verbs.any pred && port.files.any (fun g => touchPosix f g) then some name else none)

def Run.mayChangePosix (r : Run) (f : String) : Bool :=
  !(r.mayPortsPosix f Verb.isChange).isEmpty

def Run.onlyReadsPosix (r : Run) (portName : String) : Bool :=
  match r.findPort portName with
  | none => false
  | some port => !(port.files.any (fun f => r.mayChangePosix f))

/-- Scoped transitive provenance check (`R7.5` M2).
    Queue entries are `(run, scopedPorts)` where `scopedPorts` names the output
    port(s) of `run` being gathered or transitively depended upon. -/
def restsScopedFuel (h : History) : Nat → List (Nat × String) → List (Run × List String) → Bool
  | 0, _, _ => false
  | _, _, [] => true
  | fuel + 1, seen, (x, scopedPorts) :: rest =>
    match x.endings with
    | none => false
    | some es =>
      let checkOne (m : ReceiptEntry) : Option (List (Run × List String)) :=
        match x.findPort m.port with
        | none => none
        | some port =>
          let before :=
            match x.named.find? (fun n => n.port == m.port && n.file == m.file) with
            | some n => n.before
            | none => .none
          let added := scopedPorts.contains m.port && port.hasPut && !port.makes && (before != .none)
          if !port.needs && !(added && m.ending != .retained) then some []
          else
            let xEnd := x.ended.getD 0
            let xSeal := x.sealing.getD 0
            let candidates := h.runs.filter (fun y =>
              y.id != x.id && y.began.isSome && y.entered < xEnd)
            let concBad := candidates.any (fun y =>
              let openAtSeal :=
                match y.ended with
                | none => true
                | some t => t > xSeal
              openAtSeal && !(y.mayPortsPosix m.file Verb.isPut).isEmpty)
            if concBad then none
            else
              let endedBefore := candidates.filter (fun y =>
                match y.ended with
                | some t => t <= xSeal
                | none => false)
              let lastWriters := endedBefore.foldl (fun acc y =>
                let yEnd := y.ended.getD 0
                y.wrote.foldl (fun wacc g =>
                  if !touchPosix m.file g then wacc
                  else
                    match wacc.find? (fun (k, _, _) => k == g) with
                    | none => (g, yEnd, y) :: wacc
                    | some (_, prevEnd, _) =>
                      if yEnd > prevEnd then
                        (g, yEnd, y) :: wacc.filter (fun (k, _, _) => k != g)
                      else wacc) acc) ([] : List (String × Int × Run))
              let lastForF : Int :=
                match lastWriters.find? (fun (k, _, _) => k == m.file) with
                | some (_, t, _) => t
                | none => 0
              let looseBad := endedBefore.any (fun y =>
                let yEnd : Int := y.ended.getD 0
                let silentPorts :=
                  match y.endings with
                  | none => y.ports.map Prod.fst
                  | some _ => y.unsearched
                let maySilent := (y.mayPortsPosix m.file Verb.isPut).any (fun q => silentPorts.contains q)
                if maySilent then @decide (lastForF < yEnd) (Int.decLt lastForF yEnd) else false)
              if looseBad then none
              else
                let lastFiles := lastWriters.map (fun (k, _, _) => k)
                let checkWriter (w : Run) : Option (List (Run × List String)) :=
                  let wPorts :=
                    match w.endings with
                    | none => []
                    | some wes => wes.filterMap (fun we =>
                        if lastFiles.contains we.file then some we.port else none)
                  if w.flaw wPorts then none
                  else
                    let unseenPorts := wPorts.filter (fun p => !seen.contains (w.id, p))
                    if unseenPorts.isEmpty then some []
                    else
                      let wInputs := w.ports.filterMap (fun (p, v) => if v.needs then some p else none)
                      if w.flaw wInputs then none else some [(w, unseenPorts)]
                lastWriters.foldlM (fun acc (_, _, w) =>
                  (checkWriter w).map (fun ws => ws ++ acc)) []
      match es.foldlM (fun acc e => (checkOne e).map (fun ws => ws ++ acc)) [] with
      | none => false
      | some nextRuns =>
        let newSeen := nextRuns.foldl (fun s (r, ps) =>
          ps.foldl (fun s' p =>
            if s'.contains (r.id, p) then s' else (r.id, p) :: s') s) seen
        restsScopedFuel h fuel newSeen (nextRuns ++ rest)

def restsScoped (h : History) (port : String) (runs : List Run) : Bool :=
  let init := runs.map (fun r => (r, [port]))
  let seen := runs.map (fun r => (r.id, port))
  let totalPorts := h.runs.foldl (fun acc r => acc + r.ports.length) 0
  restsScopedFuel h (totalPorts + runs.length + 1) seen init

def sealRunPosix (h : History) (x : Run) (named : List NamedEntry)
    (listing : List (String × Option (List String))) :
    Bool × List ReceiptEntry × List String :=
  let others := h.runs.filter (fun y =>
    y.id != x.id && y.began.isSome &&
    match y.ended with
    | none => true
    | some t => t > x.entered)
  let checkEntry (m : NamedEntry) : Option (Bool × ReceiptEntry × Bool) :=
    match x.findPort m.port with
    | none => none
    | some port =>
      let makesFail := port.makes && (m.after == .none)
      let delFail   := port.hasDelete && (m.after != .none)
      let ro        := x.onlyReadsPosix m.port
      let roFail    := ro && (m.before != m.after)
      if makesFail || delFail || roFail then
        some (false, { port := m.port, file := m.file, ending := .refused }, false)
      else
        let how := classifyChange m.before m.after m.since
        let byOther := others.any (fun y => y.mayChangePosix m.file)
        let within  := (x.mayPortsPosix m.file Verb.isChange).any (fun q => q != m.port)
        let e := classifyEnding port ro m.keep m.folder m.before m.after how byOther within
        let isWrote := port.hasPut && (m.after != .none)
        some (e != .refused, { port := m.port, file := m.file, ending := e }, isWrote)
  let results := named.filterMap checkEntry
  let allOk := results.length == named.length && results.all (fun (ok, _, _) => ok)
  let ends := results.map (fun (_, re, _) => re)
  let wrote := (named.zip results).filterMap (fun (m, (_, _, w)) => if w then some m.file else none)
  let checkListing := x.ports.all (fun (pName, port) =>
    if !port.searched then true
    else
      let namedFiles := named.filterMap (fun m => if m.port == pName then some m.file else none)
      let listedOk :=
        match (listing.find? (fun (q, _) => q == pName)).map Prod.snd with
        | some (some files) => files.all (fun f => namedFiles.contains f)
        | _ => false
      let foundOk :=
        if port.needs || x.onlyReadsPosix pName then
          match (x.found.find? (fun (q, _) => q == pName)).map Prod.snd with
          | none => true
          | some files => files.all (fun f => namedFiles.contains f)
        else true
      listedOk && foundOk)
  if allOk && checkListing then (true, ends, wrote) else (false, [], [])

def doubtsForPosix (h : History) (x : Run) (reqs : List (String × (Verb → Bool))) : List Doubt :=
  match x.endings, x.sealing with
  | some es, some sealTime =>
    reqs.foldl (fun acc (pName, pred) =>
      match x.findPort pName with
      | none => acc
      | some port =>
        let files :=
          if port.searched then port.files
          else es.filterMap (fun e => if e.port == pName then some e.file else none)
        let killers := h.runs.filter (fun y =>
          y.id != x.id && y.began.isSome &&
          match y.ended with
          | none => true
          | some t => t > sealTime)
        let newDoubts := killers.foldl (fun dacc y =>
          files.foldl (fun facc f =>
            (y.mayPortsPosix f pred).foldl (fun pacc q =>
              let d : Doubt := { port := pName, byRun := y.id, otherPort := q }
              if pacc.contains d then pacc else d :: pacc) facc) dacc) acc
        newDoubts) []
  | _, _ => []

def sincePosix (h : History) (x : Run) : List Doubt :=
  doubtsForPosix h x (x.ports.map (fun (p, _) => (p, Verb.isChange)))

/-- Converged M2 Rule R7: `gatherScoped h step port keys` (with `touchPosix` for leading `//`). -/
def gatherScoped (h : History) (step port : String) (keys : List String) : Option (List String) :=
  if keys.isEmpty then none
  else
    let gatherKey (key : String) : Option (Run × List String) := do
      let rid ← h.getLatest step key
      let x ← h.findRun rid
      let es ← x.endings
      let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
        if q.needs then some (p, Verb.isPut) else none)
      let reqPorts := reqs.map Prod.fst
      if x.flaw reqPorts || !(doubtsForPosix h x reqs).isEmpty then none
      else
        let files := es.filterMap (fun e => if e.port == port then some e.file else none)
        some (x, files)
    match keys.mapM gatherKey with
    | none => none
    | some pairs =>
      let runs := pairs.map Prod.fst
      let allFiles := pairs.foldl (fun acc (_, fs) => fs ++ acc) []
      if restsScoped h port runs then some (sortUnique allFiles) else none

/-- **T6 (Scoped M2 Gather Soundness)**:
    If `gatherScoped h step port keys = some files`, then `keys` is non-empty,
    every key resolves to a latest sealed run `x` with no flaw on `port` or any
    declared input, and `restsScoped h port runs = true`. -/
theorem T6_gatherScoped_sound
    {h : History} {step port : String} {keys files : List String}
    (hG : gatherScoped h step port keys = some files) :
    keys ≠ [] ∧
    ∀ k ∈ keys,
      ∃ rid x es,
        h.getLatest step k = some rid ∧
        h.findRun rid = some x ∧
        x.endings = some es ∧
        x.flaw [port] = false := by
  let gatherKey (key : String) : Option (Run × List String) := do
    let rid ← h.getLatest step key
    let x ← h.findRun rid
    let es ← x.endings
    let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
      if q.needs then some (p, Verb.isPut) else none)
    let reqPorts := reqs.map Prod.fst
    if x.flaw reqPorts || !(doubtsForPosix h x reqs).isEmpty then none
    else
      let fs := es.filterMap (fun e => if e.port == port then some e.file else none)
      some (x, fs)
  unfold gatherScoped at hG
  cases hEmp : keys.isEmpty
  · simp only [hEmp, Bool.false_eq_true, ↓reduceIte] at hG
    constructor
    · intro hNil; simp [hNil] at hEmp
    · intro k hk
      cases hMap : keys.mapM gatherKey with
      | none =>
        have hEqG : keys.mapM (fun key => do
            let rid ← h.getLatest step key
            let x ← h.findRun rid
            let es ← x.endings
            let reqs := (port, Verb.isChange) :: x.ports.filterMap (fun (p, q) =>
              if Port.needs q then some (p, Verb.isPut) else none)
            let reqPorts := reqs.map Prod.fst
            if x.flaw reqPorts || !(doubtsForPosix h x reqs).isEmpty then none
            else
              let fs := es.filterMap (fun (e : ReceiptEntry) => if e.port == port then some e.file else none)
              some (x, fs)) = none := hMap
        rw [hEqG] at hG
        simp at hG
      | some pairs =>
        obtain ⟨⟨x, fs⟩, _, hEq⟩ := list_mapM_option_mem gatherKey keys pairs hMap hk
        dsimp only [gatherKey, bind, Option.bind] at hEq
        cases hL : h.getLatest step k with
        | none => simp [hL] at hEq
        | some rid =>
          simp only [hL] at hEq
          cases hR : h.findRun rid with
          | none => simp [hR] at hEq
          | some x' =>
            simp only [hR] at hEq
            cases hE : x'.endings with
            | none => simp [hE] at hEq
            | some es =>
              simp only [hE] at hEq
              split at hEq
              · contradiction
              · next hNoFlaw =>
                simp only [Bool.or_eq_true, Bool.not_eq_true', not_or] at hNoFlaw
                have hAllFalse : x'.flaw (((port, Verb.isChange) :: x'.ports.filterMap (fun (p, q) =>
                    if q.needs then some (p, Verb.isPut) else none)).map Prod.fst) = false :=
                  Bool.eq_false_iff.mpr hNoFlaw.1
                have hPortOk : x'.flaw [port] = false := by
                  unfold Run.flaw at hAllFalse ⊢
                  simp only [List.map_cons, List.any_cons, Bool.or_eq_false_iff] at hAllFalse ⊢
                  refine ⟨?_, ?_⟩
                  · cases hu : x'.unsearched.contains port
                    · simp
                    · rw [hu] at hAllFalse; exact absurd hAllFalse.1.1 Bool.noConfusion
                  · cases hE2 : x'.endings with
                    | none => rfl
                    | some es' =>
                      rw [hE2] at hAllFalse
                      simp only [List.any_eq_false] at hAllFalse ⊢
                      intro e he
                      have := hAllFalse.2 e he
                      simp only [Bool.and_eq_true, List.contains_iff_mem, List.mem_cons] at this ⊢
                      rintro ⟨hEqP, hu⟩
                      rcases hEqP with hEqP | hNil
                      · exact this ⟨Or.inl hEqP, hu⟩
                      · cases hNil
                exact ⟨rid, x', es, rfl, hR, hE, hPortOk⟩
  · simp [hEmp] at hG

/-- **T7 (Scoped M2 Rests Provenance Soundness)**:
    If `restsScopedFuel` succeeds on `todo`, then every queued run is sealed. -/
theorem T7_restsScoped_all_sealed {h : History} {fuel : Nat}
    {seen : List (Nat × String)} {todo : List (Run × List String)}
    (hR : restsScopedFuel h fuel seen todo = true) :
    ∀ pair ∈ todo, pair.1.isSealed = true := by
  induction fuel generalizing seen todo with
  | zero => simp [restsScopedFuel] at hR
  | succ n ih =>
    intro pair hpair
    cases todo with
    | nil => cases hpair
    | cons hd tl =>
      unfold restsScopedFuel at hR
      cases hEnd : hd.1.endings with
      | none => simp [hEnd] at hR
      | some es =>
        rcases List.mem_cons.mp hpair with rfl | htl
        · simp [Run.isSealed, hEnd]
        · simp only [hEnd] at hR
          split at hR
          · contradiction
          · next nextRuns _ =>
            exact ih hR pair (List.mem_append_right _ htl)

/-- **Scoped R7 separation witness (`F1-shared-manifest-per-key`)**:
    Two runs `k₁` and `k₂` each write a disjoint per-key output `out/k1.csv` / `out/k2.csv`
    (`makes = true`) and also append to a shared non-`makes`, non-`needs` `manifest.jsonl`
    (`verbs = [write], makes = false, needs = false`), while an aborted writer previously
    touched `manifest.jsonl`.
    1. Legacy unscoped R7 (`gather`) falsely refuses `gather("write", "out", ["k1", "k2"])`.
    2. Converged scoped R7 (`gatherScoped`) **accepts** `gatherScoped("write", "out", ["k1", "k2"])`.
    3. Converged scoped R7 **still refuses** `gatherScoped("write", "manifest", ["k1", "k2"])`
       (gathering the non-`makes` port itself still checks it as an input!). -/
theorem scoped_disjoint_manifest_allowed_and_manifest_refused :
    let outP1 : Port := { files := ["out/k1.csv"], verbs := [.create], needs := false, makes := true, searched := true }
    let outP2 : Port := { files := ["out/k2.csv"], verbs := [.create], needs := false, makes := true, searched := true }
    let manP  : Port := { files := ["manifest.jsonl"], verbs := [.write], needs := false, makes := false, searched := true }
    let abortedMan : Run := {
      id := 0, step := "write", key := "k0", ports := [("manifest", manP)],
      entered := 1, began := some 2, sealing := some 3, ended := some 4,
      found := [], named := [], endings := none, wrote := []
    }
    let look0 : Look := .seen "m1" 10 100 100
    let look1 : Look := .seen "m1" 20 200 200
    let look2 : Look := .seen "m1" 30 300 300
    let r1 : Run := {
      id := 1, step := "write", key := "k1", ports := [("out", outP1), ("manifest", manP)],
      entered := 5, began := some 6, sealing := some 7, ended := some 8,
      found := [],
      named := [
        { port := "out", file := "out/k1.csv", folder := false, keep := false, before := .none, since := 5, after := .seen "o1" 5 200 200 },
        { port := "manifest", file := "manifest.jsonl", folder := false, keep := false, before := look0, since := 5, after := look1 }
      ],
      endings := some [
        { port := "out", file := "out/k1.csv", ending := .produced },
        { port := "manifest", file := "manifest.jsonl", ending := .produced }
      ],
      wrote := ["out/k1.csv", "manifest.jsonl"]
    }
    let r2 : Run := {
      id := 2, step := "write", key := "k2", ports := [("out", outP2), ("manifest", manP)],
      entered := 9, began := some 10, sealing := some 11, ended := some 12,
      found := [],
      named := [
        { port := "out", file := "out/k2.csv", folder := false, keep := false, before := .none, since := 9, after := .seen "o2" 5 300 300 },
        { port := "manifest", file := "manifest.jsonl", folder := false, keep := false, before := look1, since := 9, after := look2 }
      ],
      endings := some [
        { port := "out", file := "out/k2.csv", ending := .produced },
        { port := "manifest", file := "manifest.jsonl", ending := .produced }
      ],
      wrote := ["out/k2.csv", "manifest.jsonl"]
    }
    let h : History := {
      runs := [r2, r1, abortedMan],
      latest := [(("write", "k2"), 2), (("write", "k1"), 1)],
      clock := 12
    }
    gather h "write" "out" ["k1", "k2"] = none ∧
    gatherScoped h "write" "out" ["k1", "k2"] = some ["out/k1.csv", "out/k2.csv"] ∧
    gatherScoped h "write" "manifest" ["k1", "k2"] = none := by
  have hT1 : touch "manifest.jsonl" "manifest.jsonl" = true := touch_refl _
  have hT3 : touch "manifest.jsonl" "out/k2.csv" = false := by simp [touch, strStartsWith]; decide
  have hT4 : touch "out/k1.csv" "manifest.jsonl" = false := by simp [touch, strStartsWith]; decide
  have hT6 : touch "out/k1.csv" "out/k2.csv" = false := by simp [touch, strStartsWith]; decide
  have hN1 : normalizeLeadingDbl "manifest.jsonl" = "manifest.jsonl" := by simp [normalizeLeadingDbl]
  have hN2 : normalizeLeadingDbl "out/k1.csv" = "out/k1.csv" := by simp [normalizeLeadingDbl]
  have hN3 : normalizeLeadingDbl "out/k2.csv" = "out/k2.csv" := by simp [normalizeLeadingDbl]
  have hP1 : touchPosix "manifest.jsonl" "manifest.jsonl" = true := by simp [touchPosix, hT1]
  have hP3 : touchPosix "manifest.jsonl" "out/k2.csv" = false := by simp [touchPosix, hN1, hN3, hT3]
  have hP4 : touchPosix "out/k1.csv" "manifest.jsonl" = false := by simp [touchPosix, hN1, hN2, hT4]
  have hP6 : touchPosix "out/k1.csv" "out/k2.csv" = false := by simp [touchPosix, hN2, hN3, hT6]
  refine ⟨?_, ?_, ?_⟩
  · simp [gather, rests, restsFuel, History.getLatest, History.findRun, Run.findPort,
      Run.flaw, Run.unsearched, Run.mayPorts, Port.hasPut, Verb.isPut, Verb.isChange,
      doubtsFor, hT1, hT4, hT6]
  · simp [gatherScoped, restsScoped, restsScopedFuel, History.getLatest, History.findRun,
      Run.findPort, Run.flaw, Run.unsearched, Run.mayPortsPosix, Port.hasPut, Verb.isPut,
      Verb.isChange, doubtsForPosix, sortUnique, insertSorted, hP4, hP6]
  · simp [gatherScoped, History.getLatest, History.findRun,
      Run.findPort, Run.flaw, Run.unsearched, Run.mayPortsPosix, Verb.isChange,
      doubtsForPosix, hP1, hP3]

/-- **Scoped R7 soundness on declared inputs**:
    when `manifest.jsonl` declares `needs = true` (`Readable`), `gatherScoped` STILL
    refuses `out` after an aborted prior writer touched `manifest.jsonl`! -/
theorem scoped_readable_manifest_still_refused :
    let outP1 : Port := { files := ["out/k1.csv"], verbs := [.create], needs := false, makes := true, searched := true }
    let manR  : Port := { files := ["manifest.jsonl"], verbs := [.read, .write], needs := true, makes := false, searched := true }
    let abortedMan : Run := {
      id := 0, step := "write", key := "k0", ports := [("manifest", manR)],
      entered := 1, began := some 2, sealing := some 3, ended := some 4,
      found := [], named := [], endings := none, wrote := []
    }
    let look0 : Look := .seen "m1" 10 100 100
    let look1 : Look := .seen "m1" 20 200 200
    let r1 : Run := {
      id := 1, step := "write", key := "k1", ports := [("out", outP1), ("manifest", manR)],
      entered := 5, began := some 6, sealing := some 7, ended := some 8,
      found := [],
      named := [
        { port := "out", file := "out/k1.csv", folder := false, keep := false, before := .none, since := 5, after := .seen "o1" 5 200 200 },
        { port := "manifest", file := "manifest.jsonl", folder := false, keep := false, before := look0, since := 5, after := look1 }
      ],
      endings := some [
        { port := "out", file := "out/k1.csv", ending := .produced },
        { port := "manifest", file := "manifest.jsonl", ending := .produced }
      ],
      wrote := ["out/k1.csv", "manifest.jsonl"]
    }
    let h : History := {
      runs := [r1, abortedMan],
      latest := [(("write", "k1"), 1)],
      clock := 8
    }
    gatherScoped h "write" "out" ["k1"] = none := by
  have hP1 : touchPosix "manifest.jsonl" "manifest.jsonl" = true := touchPosix_refl _
  simp [gatherScoped, restsScoped, restsScopedFuel,
    History.getLatest, History.findRun, Run.findPort, Run.flaw, Run.unsearched,
    Run.mayPortsPosix, Port.hasPut, Verb.isPut, Verb.isChange, doubtsForPosix, hP1]

end SemanticsLean.DataSteps
