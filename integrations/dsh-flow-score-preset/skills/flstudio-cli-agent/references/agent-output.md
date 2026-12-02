# Output, evidence and long-task context

Summary is the normal Agent transport. DSH adds it automatically; shell callers
append `--view summary` to the leaf command. `--output-budget` measures whole
UTF-8 response **bytes**, not tokens. Use `--help` for unfamiliar request formats.
`project edit` help includes complete request examples; write one example-shaped
JSON object, without a narrative wrapper.

- Inspect `status`, `reason_code`, `verified_scopes`, warnings and recovery first.
  `artifact_ready` means a file exists; host readback and persistence are separate.
- `output.complete:false` means transport omissions. Absence is unknown, not empty.
  Producer `context.omitted`, `truncated`, candidate phase and audio usability still
  apply even when transport is complete.
- `output.evidence` contains path, real SHA256 and `read_argv`. Use that argument
  array and add an omitted **/result/...** pointer plus fields/limit. Never rerun
  a mutation just to expand its receipt. Evidence read does not execute FL.
- For an existing producer JSON (snapshot, task, audio observations), first use
  `evidence inspect --file FILE --raw`. Its `read_argv` includes the actual hash
  and root pointer; add an exact pointer, `--fields KEY`, `--limit 8`, `--depth 1`.
- `evidence read --file RECEIPT --sha256 HASH --pointer /result/data/channels
  --match iid=7 --fields iid --fields name` selects one observed native IID.
  Repeat `--fields`; do not guess a comma-separated syntax. The reader defaults to depth0 (a bounded directory). Oversized selections
  return partial without a fake empty value; narrow fields/limit/depth. Cursor pages bind
  the file hash and selection. Mixer/clip indexes are scoped to that project
  revision, not immutable global identities.
- `freshness:stale|unknown` makes evidence historical. Obtain fresh state before
  another edit; matching tracked files says nothing about unsaved host memory.
- Read-only does not create hidden receipts. Use returned `requery` to narrow
  existing read selectors, then Full if necessary; compare source fingerprints.

For a targeted revision, prefer `project snapshot --input FILE --focus channels
--focus mixer --focus playlist --output BASELINE.json --view summary`, selecting
only needed sections. Use exact native IDs, names and units. `--since BASELINE`
compares structural state; only `delta.complete:true` permits complete equality.
A bounded baseline cannot establish that its unread tail is unchanged. Query that
section with a larger producer limit/budget before deciding.

For safe edit/render recipes, consult command-recipes.md. In particular:
`render wav --project revision.flp --output revision.wav` and
`audio inspect --input revision.wav`; neither accepts a guessed `--file` flag.
Keep production start/status/record for decisions across revisions. Preserve the
baseline path, current hash, useful evidence references and next action; do not
paste full snapshots into every checkpoint or re-enumerate parameters on resume.

`--view full --output-budget 0` returns everything this producer collected.
It does not acquire hidden plugin state or turn saved parsing into native FL
verification. Full evidence can be large; prefer exact reads. Safety facts can
exceed a small budget explicitly, so reduce the selector rather than clipping JSON.

Evidence lists choose a complete page that fits the byte budget and return a
next_cursor; do not restart from offset0. Match a known unique object name when
its native ID is not yet known, then retain that returned ID. Runtime recovery
from a reasoning-only response continues the same task from actual observations;
it does not execute reasoning as commands or grant new permissions. Inspect
existing artifacts, then make the next needed tool call or give a visible result.
