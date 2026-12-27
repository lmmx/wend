/- docs/SEMANTICS.md §16. Adapted R1–R6 from DataSteps.lean at 6b397021be.
   Finite normalized names. The caller supplies path relations, looks and clock events. -/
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

/-- Pure kernel-reducible string prefix check. -/
def strStartsWith (s pref : String) : Bool :=
  pref.toList.isPrefixOf s.toList

/-- Path touching relation (`model.py:touch`): equality or ancestor/descendant. -/
def touch (f g : String) : Bool :=
  f == g || strStartsWith f (g ++ "/") || strStartsWith g (f ++ "/")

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
  owned : Bool := true
  sharedOutput : Bool := false
  partialInput : Bool := false
  single : Bool := false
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

/-! ## Rules R3–R7: Run, Receipt, History, Doubts, Gather, Rests -/

structure NamedEntry where
  port   : String
  file   : String
  folder : Bool
  keep   : Bool
  link   : Bool := false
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
  taken      : List String := []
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
  let hasUns := portNames.any (fun p => uns.contains p && !r.taken.contains p)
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

/-- Ownership is supplied by path analysis. Even a shared singleton is unsearched. -/
def Port.valid (p : Port) : Bool :=
  if p.hasPut then !p.partialInput && (p.owned != p.sharedOutput) && (p.searched == p.owned)
  else !p.sharedOutput && (!p.partialInput || !p.searched)

theorem shared_never_searched {p : Port} (v : p.valid) (s : p.sharedOutput) :
    p.searched = false := by
  simp [Port.valid, s] at v
  exact v.2.2.trans v.2.1.2

/-- R3. The caller checks body success and declared filesystem conditions. -/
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
        let verdict := classifyEnding port ro m.keep m.folder m.before m.after how byOther within
        let e := if m.link && verdict == .produced then .unverified else verdict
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
  if allOk && checkListing && x.ports.all (·.2.valid) then (true, ends, wrote) else (false, [], [])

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

/-- R4. Offered names are the union of the wholes. Related is the result
    of the port intersection test, including when no files were offered. -/
def taken (p : Port) (related : Bool) (named offered : List String) : Bool :=
  p.partialInput && related && named.all offered.contains &&
  offered.all (fun f => !p.files.contains f || named.contains f)

theorem taken_covers {p : Port} {r : Bool} {ns os : List String} {f : String}
    (t : taken p r ns os) (o : f ∈ os) (m : f ∈ p.files) : f ∈ ns := by
  simp [taken] at t
  simpa [m] using t.2 f o

/-- Complete a successful body with the exact R4 scope of its wholes. -/
def receipt (h : History) (x : Run) (named : List NamedEntry)
    (listing : List (String × Option (List String))) (related offered : List String) :
    Option Run := do
  let (ok, ends, wrote) := sealRun h x named listing
  guard ok
  let covered := x.ports.filterMap fun (p, v) =>
    let files := named.filterMap fun m => if m.port == p then some m.file else none
    if taken v (related.contains p) files offered then some p else none
  return { x with named, endings := some ends, wrote, taken := covered }

def Run.finish (x : Run) := x.ended.getD 0
def Run.sealTime (x : Run) := x.sealing.getD 0
def Run.inputs (x : Run) := x.ports.filterMap fun (p, v) => if v.needs then some p else none
def Run.output (x : Run) (e : ReceiptEntry) : Bool :=
  (x.findPort e.port).any Port.hasPut && x.wrote.contains e.file

def sameKey (x y : Run) := x.step == y.step && x.key == y.key

/-- R5. The step includes its declaration. A key is a rendered identity. -/
def enter (h : History) (x : Run) : Option History := do
  guard (x.ports.all (·.2.valid))
  guard (!h.runs.any fun y => y.id == x.id || (sameKey x y && y.ended.isNone))
  return { runs := h.runs ++ [x], latest := h.setLatest x.step x.key x.id, clock := x.entered }


/-- R7.5. A failed key can also have left *no* file. -/
def unfinished (h : History) (x : Run) : Bool :=
  x.ports.any fun (p, v) =>
    v.needs && (!v.single || x.named.any (fun m => m.port == p && m.folder)) &&
    h.runs.any fun y =>
      y.id != x.id && y.began.isSome && y.entered < x.sealTime &&
      v.files.any y.mayChange && h.runs.any fun z =>
        sameKey z y && z.id != x.id && z.began.isSome && z.entered < x.sealTime &&
        !z.isSealed && !h.runs.any (fun w => sameKey w y && w.began.isSome &&
          z.entered < w.entered && w.entered < x.sealTime)

def accounted (h : History) (y : Run) (q : String) (bound : Int) : Bool :=
  h.runs.any fun z => sameKey z y && y.entered < z.entered &&
    z.isSealed && z.finish < bound && !z.unsearched.contains q

def latestWriter (h : History) (f : String) (bound : Int) : Option Run :=
  h.runs.foldl (fun last y =>
    if y.isSealed && y.wrote.contains f && y.finish < bound &&
        y.finish > (last.map Run.finish).getD 0 then some y else last) none

def alike (a b : Look) (folder : Bool) : Bool :=
  match a, b with
  | .seen i s m _, .seen j t n _ => i == j && (folder || (s == t && m == n))
  | _, _ => a == .hidden || b == .hidden || a == b

/-- Exact-path check. A keep cannot take a prehistory file as given. -/
def linkOK (kept : Bool) (m : NamedEntry) (w : Option Run) : Bool :=
  match w with
  | none => !kept
  | some y => (y.endings.getD []).any fun e =>
    e.file == m.file && y.output e &&
    y.named.any fun n => n.file == m.file && n.port == e.port &&
      alike n.after m.before m.folder &&
      (!kept || ((e.ending == .produced || e.ending == .retained) &&
        m.folder == n.folder && sameSeenId n.after m.before &&
        sameSeenId m.before m.after && alike m.before m.after m.folder))

theorem keep_needs_writer {m : NamedEntry} {w : Option Run} (ok : linkOK true m w) :
    ∃ y, w = some y ∧ ∃ e ∈ y.endings.getD [],
      e.file = m.file ∧ (e.ending = .produced ∨ e.ending = .retained) := by
  cases w with
  | none => simp [linkOK] at ok
  | some y =>
    simp only [linkOK, List.any_eq_true, Bool.and_eq_true, beq_iff_eq] at ok
    obtain ⟨e, he, ⟨hf, _⟩, n, _, _, hn⟩ := ok
    exact ⟨y, rfl, e, he, hf, by simp at hn; exact hn.1.1.1.1⟩

/-- Each recursive call follows a strictly earlier end. A writer is checked
    for the output in question and its inputs, never every sibling output. -/
def origins (h : History) : Nat → Run → String → Bool
  | 0, _, _ => false
  | fuel + 1, x, target =>
    x.isSealed && !x.flaw (target :: x.inputs) && !unfinished h x &&
    x.named.all fun m =>
      let kept := (x.endings.getD []).contains ⟨m.port, m.file, .retained⟩
      let added := m.port == target && m.before != .none &&
        (x.findPort target).any (fun p => p.hasPut && (kept || !p.makes))
      if !x.inputs.contains m.port && !added then true else
      let last := latestWriter h m.file x.finish
      let cutoff := (last.map Run.finish).getD 0
      let unsafePut := h.runs.any fun y =>
        y.id != x.id && y.began.isSome && y.entered < x.finish &&
        (y.ended.isNone || y.finish >= cutoff) &&
        (y.mayPorts m.file Verb.isPut).any fun q =>
          y.ended.isNone || y.finish >= x.sealTime ||
          ((!y.isSealed || y.unsearched.contains q) && (kept || !accounted h y q x.sealTime))
      linkOK kept m last && !unsafePut && h.runs.all fun y =>
        (y.endings.getD []).all fun e =>
          if y.output e && touch m.file e.file &&
             (latestWriter h e.file x.finish).any (fun z => z.id == y.id)
          then origins h fuel y e.port else true

/-- R7.6. The snapshot enumerates existing names. Its lookups return
    .none for missing files. Unknown listings fail the search. -/
structure Snapshot where
  look : String → Look
  listing : Run → String → Option (List String)

def current (disk : Snapshot) (x : Run) (targets : List String) : Bool :=
  let ports := targets ++ x.inputs
  (x.named.all fun m =>
    let now := disk.look m.file
    !ports.contains m.port || (!targets.contains m.port && (now == .none || m.after == .none)) ||
      alike m.after now m.folder) &&
  ports.all fun p => x.unsearched.contains p ||
    (disk.listing x p).any fun files =>
      files.all fun f => x.named.any (fun m => m.port == p && m.file == f)

def requirements (x : Run) (targets : List String) :=
  targets.map (fun p => (p, Verb.isChange)) ++ x.inputs.map (fun p => (p, Verb.isPut))

def gather (h : History) (disk : Snapshot) (step port : String) (keys : List String) :
    Option (List String) := do
  guard (!keys.isEmpty)
  let runs ← keys.eraseDups.mapM fun k => do
    let x ← h.findRun (← h.getLatest step k)
    guard ((x.findPort port).any Port.searched && origins h h.runs.length x port &&
      (doubtsFor h x (requirements x [port])).isEmpty && current disk x [port])
    return x
  return runs.flatMap fun x => x.named.filterMap fun m =>
    if m.port == port && m.after != .none then some m.file else none

/-- R8. None represents a receipt, some p a whole scoped to p.
    The history argument is the one just before entering the new run. -/
def rest (h : History) (disk : Snapshot) (items : List (Run × Option String)) : Bool :=
  !items.isEmpty && items.all fun (x, scope) =>
    let targets := scope.map (fun p => [p]) |>.getD (x.ports.map Prod.fst)
    h.findRun x.id == some x && x.isSealed && current disk x targets &&
      (doubtsFor h x (requirements x targets)).isEmpty

/-- The closure includes all ancestors of wholes, and only receipts with
    complete inputs. The last runs are the ones explicitly rested on. -/
def usedUp (closure : List Run) (last : List Nat) (file : String) (now : Look) : Bool :=
  let inputs := closure.flatMap fun x =>
    x.named.filterMap fun m =>
      if x.inputs.contains m.port && m.after != .none then some (x, m) else none
  let readers := inputs.filter fun (_, m) => m.file == file && !m.folder && m.after != .hidden
  !readers.isEmpty && readers.all fun (x, m) =>
    sameSeenId now m.after && alike now m.after false &&
      (last.contains x.id || x.named.all fun o =>
        !(x.findPort o.port).any Port.makes || o.after == .none ||
          inputs.any (fun (_, i) => touch i.file o.file))

def mayDelete (closure : List Run) (last : List Nat) (file : String) (now : Look)
    (readsSamePort writes : Bool) :=
  (readsSamePort && writes) || usedUp closure last file now

/-- R9. After strict JSON decoding, validation of complete records and
    exclusion of a torn final record, missing ends count as failures. -/
inductive Mode where | normal | migrateV1
  deriving DecidableEq

def accepts : Mode → Nat → Bool
  | .normal, 2 | .migrateV1, 1 => true
  | _, _ => false

theorem unknown_refused (m : Mode) (v : Nat) (h : v ≠ 1) (k : v ≠ 2) :
    accepts m v = false := by
  unfold accepts
  split <;> simp_all

def recover (x : Run) (nextEntry opened : Int) : Run :=
  if x.ended.isSome then x else
    { x with ended := some (min nextEntry opened), endings := none, wrote := [], taken := [] }

theorem interrupted_cannot_produce (x : Run) (n t : Int) (h : x.ended = none) :
    (recover x n t).isSealed = false ∧ (recover x n t).wrote = [] := by
  simp [recover, h, Run.isSealed]

/- End-to-end decisions over a small history. The same-path writer
   precedes two keeps. Removing it or inserting a failure must refuse. -/
private def sampleLook := Look.seen "inode" 5 42 50
private def attempt (i : Nat) (how : Ending) : Run :=
  let t : Int := 4 * i
  let p : Port := ⟨["f"], [.create], false, true, true, true, false, false, true⟩
  let m : NamedEntry :=
    { port := "out", file := "f", folder := false,
      keep := how == .retained, before := if how == .produced then .none else sampleLook,
      since := 30000000, after := sampleLook }
  { id := i, step := "split", key := "k", ports := [("out",p)], entered := t+1,
    began := some (t+2), sealing := some (t+3), ended := some (t+4), found := [],
    named := [m], endings := some [⟨"out","f",how⟩], wrote := ["f"] }

private def disk : Snapshot := ⟨fun _ => sampleLook, fun _ _ => some ["f"]⟩
private def check (prior : List Run) :=
  let h : History := ⟨prior ++ [attempt 2 .retained, attempt 3 .retained],
                       [(("split","k"),3)], 16⟩
  gather h disk "split" "out" ["k"]

example : check [attempt 0 .produced] = some ["f"] := by decide +kernel
example : check [] = none := by decide +kernel
example : check [attempt 0 .unverified] = none := by decide +kernel
example : check [attempt 0 .produced, { attempt 1 .produced with endings := none, wrote := [] }]
    = none := by decide +kernel
example : check [{ attempt 0 .produced with
    named := [{ (attempt 0 .produced).named.head! with after := .seen "other" 5 42 50 }] }]
    = none := by decide +kernel

/-- A writer ending during sealing is a doubt even when it is the latest
    exact writer, including deep in another run's provenance. -/
private def copyRun (i : Nat) (src dst : String) (start stop : Int) : Run :=
  let input : Port := ⟨[src], [.read], true, false, true, true, false, false, true⟩
  let output : Port := ⟨[dst], [.create], false, true, true, true, false, false, true⟩
  let m := (attempt 0 .produced).named.head!
  { (attempt i .produced) with
    step := dst, entered := start, began := some (start+1),
    sealing := some (start+2), ended := some stop, ports := [("in",input),("out",output)],
    named := [{ m with port := "in", file := src, before := sampleLook }, { m with file := dst }],
    endings := some [⟨"in",src,.observed⟩, ⟨"out",dst,.produced⟩], wrote := [dst] }

private def chain (extra : List Run) : History :=
  ⟨[attempt 0 .produced, copyRun 1 "f" "b" 5 13] ++ extra ++ [copyRun 3 "b" "c" 14 17],
    [(("c","k"),3)], 17⟩

private def chainDisk : Snapshot :=
  ⟨fun _ => sampleLook, fun x p => (x.findPort p).map Port.files⟩

example : gather (chain []) chainDisk "c" "out" ["k"] = some ["c"] := by decide +kernel
example : gather (chain [attempt 2 .retained]) chainDisk "c" "out" ["k"] = none := by
  decide +kernel
example : gather (chain []) { chainDisk with look := fun _ => .none } "c" "out" ["k"] =
    none := by decide +kernel

private def chunks : Port :=
  ⟨["0","1","2"], [.read], true, false, false, false, false, true, false⟩
example : taken chunks true ["0"] ["0","1"] = false := by decide
example : taken chunks true ["1","0"] ["0","1"] = true := by decide
example : usedUp [copyRun 1 "f" "b" 5 13] [] "f" sampleLook = false := by decide +kernel
example : usedUp [copyRun 1 "f" "b" 5 13, copyRun 3 "b" "c" 14 17] [3] "f" sampleLook =
    true := by decide +kernel

end SemanticsLean.DataSteps
