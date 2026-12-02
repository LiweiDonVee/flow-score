---
name: flstudio-cli-agent
description: Compose, revise, inspect, mix, render, and deliver FL Studio projects through flstudio-cli, using recoverable saved copies and actual audio evidence. Also supports explicitly addressed private live workers.
---

# FL Studio CLI Agent

Deliver the musical result the user asked for, its editable project, and concise
reproducible evidence. Keep the latest user feedback authoritative. CLI success,
a listener's opinion, and user acceptance are different facts.

## Orient and retain the useful state

When `workspace_files` and `flstudio` tools are present, use the
[protected workspace adapter](references/protected-workspace.md). It replaces
the shell examples below with an argument-array tool and recoverable task files.

```powershell
$fl = Join-Path $env:USERPROFILE '.local\bin\flstudio.exe'
& $fl --version
& $fl capabilities
& $fl project snapshot --input song.flp --focus project --focus channels --view summary
```

Resolve the executable once. DSH chooses Summary automatically. With a shell,
use `--view summary` for normal work; legacy output remains available. Read
[output and evidence](references/agent-output.md) when expanding an omitted object.
Do not repeat a write to obtain its details: read its hash-bound receipt.
Expand only information that changes the next musical decision. Use `project snapshot --focus project --focus channels --budget
8000 --output snapshot.json` and `--since snapshot.json` for structural changes;
omitted sections are unknown, not unchanged.

Locate passages with `playlist list --from-bar 48 --to-bar 49`, adding a
track or exact Pattern name as needed. Carry `source_sha256` into the edit.
See [command recipes](references/command-recipes.md) for the edit request.
For clip gain, mute or source windows, use `playlist list` or snapshot
`--focus playlist --detail`; a non-detail snapshot is an overview. After a
targeted edit prefer `project diff --before SOURCE --after NEW` to verify the
changed scope instead of re-inspecting the entire project and its evidence.
Use `--details` for saved Sytrus overrides and Wrapper change values.
`equal:null` means some changed bytes lie outside the decoded comparison.

For work spanning revisions, create a small recoverable workfile after the first
saved project: `production start --project song.flp --brief "USER GOAL" --output
production.json`. Resume with `production resume --state production.json`.
`render wav --state production.json --receipt render.json` registers the export
before FL starts. Resume can verify the checkpoint
against the saved project and WAV, including when the export finished before
the workfile was updated.
`production record --state production.json --request update.json` records the
current project, baseline, actual user words, hypothesis, evidence, decision and
next action. It does not compose music or verify taste. Read
[revision workflow](references/production-loop.md) for its compact request and
feedback examples. Update at meaningful decisions, not after every command.

## Make the next musical decision

Start with a representative passage when the central motif, instrument, groove
or reference direction is uncertain; choose its length for the question. Listen
before expanding an unproven lead into a whole arrangement. A clear existing
passage does not need to be rebuilt or tested again.

For feedback, distinguish melody/phrasing, arrangement/register, timbre,
performance, and mix level before choosing a remedy. "Not catchy" may need a
motif and breathing space, not a louder fader. Keep a recoverable baseline and
state what the next edit should improve and what it should preserve. Change
related elements together when one musical intention requires it.

When the main model and its actual route receive audio bytes, prefer its direct
listening with the full creative context. Use a separate evaluator only when
direct listening is unavailable or a second opinion addresses a specific doubt;
do not send every iteration to another Gemini merely for approval. Model names,
file paths and a separate evaluator's text are not proof of direct listening.
After an unsupported-route response or a user instruction against direct
audio input, use file links and signal evidence for this chat.

With `attach_audio`, queue a ready preview/comparison for the next CURRENT main
request. After its response, use `audio_receipt` with your assessment and a new
`output_file` for a reusable listening receipt. Queued is not heard; only a
completed native request sets `agent_received_audio_directly:true`. Successful
clips are not reuploaded on every later turn; explicitly `relisten:true` if the
next decision needs to hear them again. `fallback_required` names an unsupported
route; only then or for a specific second opinion use `listen_audio`.

Use actual audio listening when available. `audio preview` renders an addressed
FL passage; `audio import` prepares an existing audio/video reference without
routing it through a Sampler. Both produce `preview.json`. In DSH, `attach_audio`
uses the current supported main route; `listen_audio` is the separate fallback
which returns another model's text. Ask a neutral
question with timestamps and counterevidence, save `output_file`, and reuse a
relevant receipt. Read [audio listening](references/audio-listening.md) for
scope, A/B conditions, import, coverage, and receipt handling.

A listener can confuse A/B labels or invent instruments. If its factual claim
contradicts the controlled edit or audio evidence, record the conflict and keep
its preference provisional; do not choose or modify a project on that claim.

Signal analysis diagnoses technical questions: `audio analyze --purpose
pitch|envelope|harmonics|delay|overview`. Check `usability` and `reason_code`;
null stays unknown. Frequency shares, RMS, note counts and a spectrogram cannot
establish naturalness, musicality, source architecture, or user satisfaction.
Do only the calibration needed for an uncertain control; never turn a previous
failure into a requirement to calibrate every parameter on every project.

## Edit, verify, and deliver

- Prefer one JSON request per musical intention. Use `project build` for new
  work and `project edit`/`notes replace` for revisions. Use `--dry-run` while a
  request is uncertain. Write a new FLP; preserve sources and prior candidates.
- Pattern indices start at 1; channel/Mixer/slot indices start at 0. Use returned
  PPQ and units. Sampler root and sounding pitch are not established by a filename
  or WAV `smpl` field; test the actual channel when that mapping matters.
- Saved curves support `automation list/edit/create`; private live recording
  uses `recording prepare/start/status/verify`, then `session save`. Read the
  [command recipes](references/command-recipes.md) for units, Slide, source windows,
  channel/IID selection and controlled tests. Do not infer milliseconds or dB
  from raw values, or change curve semantics to fit a guessed explanation.
- Validate the changed artifact. For a composition/mix milestone, use real FL
  `render wav` and `audio inspect`; check silence, duration, peak/RMS and channels.
  For release metering use `audio loudness --input MIX.wav` on the full export.
  `unknown`, silence and truncation remain unresolved. A parameter readback does
  not replace rendering when the claim concerns sound.
- Avoid shell regex surgery over a large composition generator. Keep musical
  data in explicit requests; use precise edits for code. Check process exit and
  CLI `status` before consuming an output. Printing a filename does not create it.
- Final audio and project must describe the same revision. Check referenced
  assets and requested exports. A new hash makes old listening evidence historical.
  Deliver paths, concrete changes and material remaining limits at the user's
  requested length; do not claim all subjective criteria are "perfect".

## Plugin design and private live work

For new or revised plugin sounds load `flstudio-sound-design`. Prepare the actual
excerpt and delegate with `design_sound` when that tool is present. Give the child
absolute task/result paths, musical role and fixed parts; it does not inherit this
chat. Read its compact `result.json`, then apply into a new copy. Candidate `ready`
means native state evidence, not a taste verdict. Preserve provisional listening
status. Use `sound-design status` on resume; no repeated enumeration or polling.

For commercial EDM, use the [warm Progressive workflow](references/edm-instruments.md)
to separate articulation/source/balance from harshness. Sytrus remains the deep
adapter; FLEX and GMS add calibrated alternatives, and Surge String is a distinct
physical-model option rather than an automatic claim of naturalness.

For a broader local palette, use [selected resource discovery](references/resource-library.md)
instead of listing whole sample packs. [Beatmaking](references/beatmaking.md)
remains a first-class workflow alongside commercial EDM.

Saved-project work does not change the user's open FL window. Live writes need
host readback and do not save. Use only a CLI-owned worker and the same explicit
`--session` file for UI/live work; fresh screenshot/receipt before input, getter
or saved readback afterwards, and stop the owned worker when its checkpoint is
saved. Do not operate an unrelated FL instance.

Read [music production](references/music-production.md) only for an unresolved
arrangement/mix decision. Commands and plugin specifics remain in their focused
references, not in every prompt.
