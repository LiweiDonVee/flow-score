# Recoverable musical revisions

The workfile is a small resumption aid, not a phase gate or an aesthetic score.
It retains project and evidence paths so a model change or context compaction
does not erase a musical decision. Latest user instructions override stale state.

## Start, record, resume

```powershell
& $fl production start --project draft.flp --brief 'Preserve the user goal and constraints' --output production.json
& $fl production status --state production.json
& $fl production record --state production.json --request revision.json
& $fl production resume --state production.json
```

Use `render wav --project draft.flp --output mix.wav --receipt render.json
--state production.json` to register the expected artifacts before export.
`production resume --state production.json` then finds completed receipts
even when the turn stopped before another record. It checks the FLP, WAV and
known channel sample hashes. Use `--render-receipt render.json` to supply an
older export explicitly. Check `reusable_renders` and investigate
`unresolved_renders` before starting a new export. A new explicit
`render_receipts` list in `production record` confirms which current exports
to retain. Put the remaining work in `pending`.

A revision request can update just the fields that changed:

```json
{
  "expected_revision": 1,
  "current_project": "E:/music/work/draft-02.flp",
  "hypothesis": "The piano motif is masked during horn entries; shorten the response before changing levels.",
  "decision": {"action": "revise", "reason": "User reports an unclear melody; preserve the approved drum groove."},
  "next_action": "Hear the revised phrase in context and decide whether its line is easier to follow.",
  "delivery": {"status": "working"}
}
```

Additional fields: `brief`, `constraints` (string array), `accepted_user_words`
(exact relevant user words, not inferred approval), and `evidence`:

```json
{"evidence":[{"role":"current","preview":"E:/music/work/p02/preview.json","receipt":"E:/music/work/p02/listening.json","purpose":"Piano phrase clarity"}]}
```

Evidence roles are `current`, `baseline`, or `reference`. Preserve earlier
references when supplying the updated array. `status` checks hashes and reports
stale or unmatched evidence; old opinions do not become opinions about a new FLP.
Current and baseline projects remain separate; `record` changes only the state
file and retains the exact prior small revision. It does not edit either FLP.

Delivery states are `working`, `ready`, `delivered`, `blocked`. `ready` means a
candidate is prepared; `delivered` records delivery, not user acceptance. Keep a
concrete next action or blocker. Never interpret an ambiguous short reply such
as "就行" as an automatic satisfaction event; use the actual conversation.

## A flexible decision loop

1. Read the latest feedback and baseline. Name the most plausible musical cause.
2. Choose the cheapest observation that distinguishes it: actual context listening,
   a single dry note for pitch/control mapping, or a focused structure readback.
3. Make the related edit into a new copy. Verify the specific changed behavior.
4. Keep, revise, or revert with a reason. Extend to the full arrangement when the
   local decision is useful; inspect transitions and full export at delivery.

These are decision aids, not a mandatory new experiment after every note. A/B
helps when two plausible versions remain or gain may bias preference. A direct
correction with clear evidence needs no artificial competitor. Do not demand a
fixed excerpt length, candidate count or number of listening rounds.

Feedback examples:

| Feedback | First distinction to make |
| --- | --- |
| Melody is unclear | No memorable phrase, competing register, or insufficient level? |
| Horn sounds artificial | Source/timbre, note articulation, phrase breaths, or processing? |
| Drums are buried | Arrangement masking, transient balance, or bus dynamics? |
| Too bright/thin | Register, harmonic balance, phase, or level? |

The rendered comparison can support an audible difference. It cannot prove a
specific processing mechanism unless a controlled experiment isolates it.

## Keep diagnosis separate from speculation

Use listening to settle musical uncertainties before constructing more signal
probes. A failed experiment or an agent's historical self-diagnosis is not a new
tool invariant: verify units, PPQ, actual rendered behavior and the responsible
layer before changing automation or pitch rules. Preserve productive musical
revisions and explicit user feedback when switching models or resuming work.

## Runtime recovery and useful progress

The scoped DSH workflow observes actual `production` CLI envelopes and remembers
the workfile, as well as actual current FL-tool observations. On a
reasoning-only/empty stop in the active task, it
steers with an attributed workflow notice once per distinct actual observation,
up to four per turn. No workfile is required during initial observation. A second
empty stop without new information, or reaching that cap, emits a visible
unfinished-status notice and stops. A visible answer, delivered/blocked state or
cancellation is not automatically continued. No user message is fabricated.
On a terminal model transport or server error, DSH records where to resume.
When the user continues, check the saved files and finish the pending action.

Progress is a changed project/evidence/decision/hypothesis/next action, not a new
revision number, count of commands, or use of different tools. If observations
repeat without changing the decision, keep the best baseline and choose a different
hypothesis or state the missing information. Do not silently repeat side effects.

The scoped compactor selects supported reasoning controls and preserves native
retention/commit rules. A deterministic configuration error keeps the original
error, suppresses identical automatic attempts until configuration changes, and
points back to the workfile. It does not silently switch provider or edit credentials.
