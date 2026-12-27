/-
  TraceChecker.lean — Decidable Lean 4 JSONL trace checker replaying
  `experiments/data_steps/semantics.md` traces directly against the
  formalized R1–R7 rules in `SemanticsLean.DataSteps`.
-/

import Lean.Data.Json
import SemanticsLean.DataSteps

namespace SemanticsLean.TraceChecker

open Lean (Json)
open SemanticsLean.DataSteps

structure Stats where
  traces     : Nat := 0
  enters     : Nat := 0
  exits      : Nat := 0
  sinces     : Nat := 0
  gathers    : Nat := 0
  stands     : Nat := 0
  wholes     : Nat := 0
  observed   : Nat := 0
  retained   : Nat := 0
  produced   : Nat := 0
  unverified : Nat := 0
  refused    : Nat := 0
  deriving Repr

def Stats.merge (a b : Stats) : Stats :=
  { traces     := a.traces + b.traces
    enters     := a.enters + b.enters
    exits      := a.exits + b.exits
    sinces     := a.sinces + b.sinces
    gathers    := a.gathers + b.gathers
    stands     := a.stands + b.stands
    wholes     := a.wholes + b.wholes
    observed   := a.observed + b.observed
    retained   := a.retained + b.retained
    produced   := a.produced + b.produced
    unverified := a.unverified + b.unverified
    refused    := a.refused + b.refused }

def Stats.recordEnding (s : Stats) : Ending → Stats
  | .observed   => { s with observed   := s.observed + 1 }
  | .retained   => { s with retained   := s.retained + 1 }
  | .produced   => { s with produced   := s.produced + 1 }
  | .unverified => { s with unverified := s.unverified + 1 }
  | .refused    => { s with refused    := s.refused + 1 }

private def getField (j : Json) (k : String) : Except String Json :=
  j.getObjVal? k

private def getStr (j : Json) (k : String) : Except String String := do
  (← getField j k).getStr?

private def getBool (j : Json) (k : String) : Except String Bool := do
  (← getField j k).getBool?

private def getInt (j : Json) (k : String) : Except String Int := do
  (← getField j k).getInt?

private def getNat (j : Json) (k : String) : Except String Nat := do
  (← getField j k).getNat?

private def getArr (j : Json) (k : String) : Except String (Array Json) := do
  (← getField j k).getArr?

private def parseVerb : String → Except String Verb
  | "read"   => .ok .read
  | "list"   => .ok .list
  | "create" => .ok .create
  | "write"  => .ok .write
  | "delete" => .ok .delete
  | s        => .error s!"unknown verb: {s}"

private def parseLook (j : Json) : Except String Look := do
  if j.isNull then
    return .none
  let arr ← j.getArr?
  if arr.isEmpty then
    return .hidden
  if arr.size != 4 then
    throw s!"expected 4-element stat look, got {arr.size}"
  let id ← arr[0]!.getStr?
  let sz ← arr[1]!.getInt?
  let mt ← arr[2]!.getInt?
  let ct ← arr[3]!.getInt?
  return .seen id sz mt ct

private def parseStrList (j : Json) : Except String (List String) := do
  let arr ← j.getArr?
  arr.toList.mapM (fun x => x.getStr?)

private def parsePort (j : Json) : Except String Port := do
  let files ← parseStrList (← getField j "files")
  let verbStrs ← parseStrList (← getField j "verbs")
  let verbs ← verbStrs.mapM parseVerb
  let needs ← getBool j "needs"
  let makes ← getBool j "makes"
  let searched ← getBool j "searched"
  return { files, verbs, needs, makes, searched }

private def parseObjEntries (j : Json) : Except String (List (String × Json)) := do
  match j with
  | .obj m => return m.toList
  | _ => throw "expected JSON object"

private def parseNamedEntry (j : Json) : Except String NamedEntry := do
  let port ← getStr j "port"
  let file ← getStr j "file"
  let folder ← getBool j "folder"
  let keep ← getBool j "keep"
  let before ← parseLook (← getField j "before")
  let since ← getInt j "since"
  let after ← parseLook (← getField j "after")
  return { port, file, folder, keep, before, since, after }

private def parseReceiptEntry (j : Json) : Except String ReceiptEntry := do
  let arr ← j.getArr?
  if arr.size != 3 then
    throw s!"expected 3-element ending tuple, got {arr.size}"
  let port ← arr[0]!.getStr?
  let file ← arr[1]!.getStr?
  let howStr ← arr[2]!.getStr?
  let ending ← match howStr with
    | "observed"   => .ok .observed
    | "retained"   => .ok .retained
    | "produced"   => .ok .produced
    | "unverified" => .ok .unverified
    | "refused"    => .ok .refused
    | s            => .error s!"unknown ending: {s}"
  return { port, file, ending }

private def parseDoubt (j : Json) : Except String Doubt := do
  let arr ← j.getArr?
  if arr.size != 3 then
    throw s!"expected 3-element doubt tuple, got {arr.size}"
  let port ← arr[0]!.getStr?
  let byRun ← arr[1]!.getNat?
  let otherPort ← arr[2]!.getStr?
  return { port, byRun, otherPort }

private def tick (h : History) : History × Int :=
  let c := h.clock + 1
  ({ h with clock := c }, c)

private def updateRun (h : History) (r : Run) : History :=
  { h with runs := r :: h.runs.filter (fun x => x.id != r.id) }

private def insertSortedReceipt (x : ReceiptEntry) : List ReceiptEntry → List ReceiptEntry
  | [] => [x]
  | y :: ys =>
    let kx := (x.port, x.file, x.ending.toString)
    let ky := (y.port, y.file, y.ending.toString)
    if kx.1 < ky.1 || (kx.1 == ky.1 && (kx.2.1 < ky.2.1 || (kx.2.1 == ky.2.1 && kx.2.2 ≤ ky.2.2))) then
      x :: y :: ys
    else
      y :: insertSortedReceipt x ys

private def sortReceipts (xs : List ReceiptEntry) : List ReceiptEntry :=
  xs.foldl (fun acc x => insertSortedReceipt x acc) []

private def insertSortedDoubt (x : Doubt) : List Doubt → List Doubt
  | [] => [x]
  | y :: ys =>
    if x == y then y :: ys
    else if x.port < y.port || (x.port == y.port && (x.byRun < y.byRun || (x.byRun == y.byRun && x.otherPort ≤ y.otherPort))) then
      x :: y :: ys
    else
      y :: insertSortedDoubt x ys

private def sortDoubts (xs : List Doubt) : List Doubt :=
  xs.foldl (fun acc x => insertSortedDoubt x acc) []

private def traceIdStr (j : Json) : String :=
  match j.getObjVal? "id" with
  | .ok (.str s) => s
  | .ok (.num n) => toString n
  | _ => "?"

private def replayEvent (where_ : String) (useScoped : Bool) (h : History) (stats : Stats) (ev : Json) :
    Except String (History × Stats) := do
  let kind ← getStr ev "do"
  match kind with
  | "enter" =>
    let rid ← getNat ev "run"
    let step ← getStr ev "step"
    let key ← getStr ev "key"
    let portEntries ← parseObjEntries (← getField ev "ports")
    let ports ← portEntries.mapM (fun (pName, pj) => do
      let p ← parsePort pj
      return (pName, p))
    let foundEntries ← parseObjEntries (← getField ev "found")
    let found ← foundEntries.mapM (fun (pName, fj) => do
      let obj ← parseObjEntries fj
      return (pName, obj.map Prod.fst))
    let (h1, tEnter) := tick h
    let (h2, tBegan) := tick h1
    let run : Run := {
      id := rid, step := step, key := key, ports := ports,
      entered := tEnter, began := some tBegan, sealing := none, ended := none,
      found := found, named := [], endings := none, wrote := []
    }
    let h3 := { updateRun h2 run with latest := h2.setLatest step key rid }
    return (h3, { stats with enters := stats.enters + 1 })
  | "exit" =>
    let rid ← getNat ev "run"
    let raised ← getBool ev "raised"
    let namedArr ← getArr ev "named"
    let named ← namedArr.toList.mapM parseNamedEntry
    let listingEntries ← parseObjEntries (← getField ev "listing")
    let listing ← listingEntries.mapM (fun (pName, lj) => do
      if lj.isNull then return (pName, none)
      else return (pName, some (← parseStrList lj)))
    let expSealed ← getBool ev "sealed"
    let some r := h.findRun rid
      | throw s!"{where_}: unknown run {rid}"
    let (h1, tSeal) := tick h
    let r1 : Run := { r with named := named, sealing := some tSeal }
    let (sealOk, gotEnds, gotWrote) :=
      if raised then (false, [], [])
      else if useScoped then sealRunPosix h1 r1 named listing
      else sealRun h1 r1 named listing
    let (h2, tEnd) := tick h1
    let r2 : Run :=
      if sealOk then { r1 with ended := some tEnd, endings := some gotEnds, wrote := gotWrote }
      else { r1 with ended := some tEnd, endings := none, wrote := [] }
    if sealOk != expSealed then
      throw s!"{where_}: exit sealed mismatch for run {rid}: got {sealOk}, expected {expSealed}"
    let mut s1 := { stats with exits := stats.exits + 1 }
    if sealOk then
      let expEndsArr ← getArr ev "endings"
      let expEnds ← expEndsArr.toList.mapM parseReceiptEntry
      let gotSorted := sortReceipts gotEnds
      let expSorted := sortReceipts expEnds
      if gotSorted != expSorted then
        throw s!"{where_}: endings mismatch for run {rid}:\n  got: {repr gotSorted}\n  exp: {repr expSorted}"
      let expUns ← parseStrList (← getField ev "unsearched")
      let gotUns := sortUnique r2.unsearched
      let expUnsSorted := sortUnique expUns
      if gotUns != expUnsSorted then
        throw s!"{where_}: unsearched mismatch for run {rid}: got {repr gotUns}, exp {repr expUnsSorted}"
      s1 := gotEnds.foldl (fun acc e => acc.recordEnding e.ending) s1
    return (updateRun h2 r2, s1)
  | "since" =>
    let rid ← getNat ev "run"
    let expArr ← getArr ev "doubts"
    let expDoubts ← expArr.toList.mapM parseDoubt
    let some r := h.findRun rid
      | throw s!"{where_}: unknown run {rid}"
    let gotDoubts := sortDoubts (if useScoped then sincePosix h r else since h r)
    let expSorted := sortDoubts expDoubts
    if gotDoubts != expSorted then
      throw s!"{where_}: since doubts mismatch for run {rid}:\n  got: {repr gotDoubts}\n  exp: {repr expSorted}"
    let s1 := { stats with
      sinces := stats.sinces + 1,
      stands := stats.stands + (if gotDoubts.isEmpty then 1 else 0) }
    return (h, s1)
  | "gather" =>
    let step ← getStr ev "step"
    let port ← getStr ev "port"
    let ofKeys ← parseStrList (← getField ev "of")
    let expJson ← getField ev "files"
    let expFiles : Option (List String) ←
      if expJson.isNull then pure none
      else pure (some (sortUnique (← parseStrList expJson)))
    let gotFiles :=
      if useScoped then gatherScoped h step port ofKeys
      else gather h step port ofKeys
    if gotFiles != expFiles then
      throw s!"{where_}: gather mismatch for ({step}, {port}, {repr ofKeys}):\n  got: {repr gotFiles}\n  exp: {repr expFiles}"
    let s1 := { stats with
      gathers := stats.gathers + 1,
      wholes  := stats.wholes + (if gotFiles.isSome then 1 else 0) }
    return (h, s1)
  | other => throw s!"{where_}: unknown event kind '{other}'"

/-- Replay one JSON object trace line. -/
def replayTrace (line : String) (useScoped : Bool := true) : Except String Stats := do
  let j ← Json.parse line
  let tid := traceIdStr j
  let events ← getArr j "events"
  let mut h := History.empty
  let mut stats : Stats := { traces := 1 }
  let mut idx := 0
  for ev in events do
    let where_ := s!"trace {tid}, event {idx}"
    let (h', s') ← replayEvent where_ useScoped h stats ev
    h := h'
    stats := s'
    idx := idx + 1
  return stats

/-- Replay every non-empty line of a JSONL file content string. -/
def replayJsonl (content : String) (useScoped : Bool := true) : Except String Stats := do
  let mut total : Stats := {}
  let lines := content.splitOn "\n"
  for line in lines do
    let trimmed := line.trimAscii.toString
    if !trimmed.isEmpty then
      let s ← replayTrace trimmed useScoped
      total := total.merge s
  return total

end SemanticsLean.TraceChecker
