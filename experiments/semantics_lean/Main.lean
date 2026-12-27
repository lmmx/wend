import SemanticsLean.TraceChecker

open SemanticsLean.TraceChecker

def main (args : List String) : IO UInt32 := do
  let (useScoped, files) :=
    match args with
    | "--legacy" :: rest => (false, rest)
    | "--scoped" :: rest => (true, rest)
    | _ => (true, args)
  let paths :=
    if files.isEmpty then
      if useScoped then
        [ "fixtures/traces.jsonl",
          "fixtures/adversarial_traces.jsonl",
          "fixtures/adversarial_traces_m2.jsonl",
          "fixtures/wikidata_traces.jsonl" ]
      else
        [ "fixtures/traces.jsonl",
          "fixtures/adversarial_traces.jsonl" ]
    else
      files
  let mode := if useScoped then "scoped" else "legacy"
  let mut grandTotal : Stats := {}
  for path in paths do
    let exists? ← System.FilePath.pathExists path
    if !exists? then
      IO.eprintln s!"error: trace file not found: {path}"
      return 1
    let content ← IO.FS.readFile path
    match replayJsonl content useScoped with
    | .error err =>
      IO.eprintln s!"FAIL [{mode}] {path}: {err}"
      return 1
    | .ok stats =>
      IO.println s!"OK [{mode}] {path}: traces={stats.traces} enter={stats.enters} exit={stats.exits} since={stats.sinces} gather={stats.gathers} stands={stats.stands} whole={stats.wholes} produced={stats.produced} retained={stats.retained} observed={stats.observed} unverified={stats.unverified}"
      grandTotal := grandTotal.merge stats
  IO.println s!"TOTAL [{mode}]: traces={grandTotal.traces} events={grandTotal.enters + grandTotal.exits + grandTotal.sinces + grandTotal.gathers} enter={grandTotal.enters} exit={grandTotal.exits} since={grandTotal.sinces} gather={grandTotal.gathers}"
  return 0
