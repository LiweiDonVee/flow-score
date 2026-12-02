# Addressed audio and neutral listening

Check `audio preview --help` and `audio import --help` in the installed CLI.
A model name does not establish that the current chat receives audio.

## Prefer the main listener

If the main model's current route actually accepts audio bytes, let it listen
directly using the existing musical context. Independent evaluation is a fallback
or a deliberate second opinion on a named uncertainty. Do not automatically
offload every candidate or ask a second Gemini to approve the main model's work.
The fixed rubric cannot prevent flattery, invented parts or A/B reversals.

The original DSH rc.5 file path still becomes handle text. This integration adds
an explicit `attach_audio` bridge for declared native routes; a filename or model
name alone never enables it. The local verified route is pin-gemini /
gemini-3.8-flash over native Gemini generateContent. Unknown routes return
`fallback_required`; use an independently attributed opinion only when needed.

Call `attach_audio` with preview_manifest, optional reference_manifest/artifact IDs
and one concrete question. The next main request carries actual bytes alongside
this conversation, images and tools. Its queued receipt does not prove delivery.
After the main response, call `audio_receipt` with optional assessment and new
output_file; pass that exact JSON to production or sound-design report --listening.
It records actual delivery hashes, coverage and the current main model. Reading a
receipt does not send audio again. Later turns retain text observations; use
`relisten:true` only when another actual audition changes the next decision.

Do not treat text-only continuation, a compaction summary or a pending attachment
as freshly heard audio. Native tools are required; nested PTC attachments and
pending cross-Session forks explicitly report unsupported. No ASAR patch is used.

## Existing reference audio/video

```powershell
& $fl audio import --input reference.mp4 --output-dir reference-01 --start-seconds 5 --end-seconds 27 --encoding auto
```

This decodes/crops the existing audio without FL or Sampler playback, preserves
the source, and produces `reference-01/preview.json` with source/artifact hashes
and conversion details. Use `--dry-run` for a proposed import. Do not build a
fake FLP merely to pass an external reference to the listener. Check returned
status and warnings before consuming a path: a technically ready but silent
window does not supply audible listening evidence. Choose an audible window.
When `audio_listening_encoding_failed` leaves a partial manifest, the `audio`
artifact is the verified WAV. A shorter WAV window can fit routes with a size cap.

## Render an actual FL context

```powershell
& $fl audio preview --project music.flp --request listen.json --output-dir listen-01
```

| Object | Request |
| --- | --- |
| Timbre | `{"scope":"timbre","channel":0}`; add test `notes` and `processing:"mix"` when needed |
| Pattern | `{"scope":"pattern","pattern":1}` |
| Piano Roll | `{"scope":"piano_roll","pattern":1,"channel":0}` |
| Mixer | `{"scope":"track","kind":"mixer","track":2}` |
| Playlist | `{"scope":"track","kind":"playlist","track":1}` |
| Full mix | `{"scope":"song"}` |

Standalone Pattern/Piano Roll omit song Automation Clips. Add
`occurrence:{"clip_index":N}` for the native song occurrence. Mixer preview is
post-insert/fader directly to a neutral Master, retaining upstream input/sidechain
but excluding downstream buses; it is not an exact mix contribution. Channel/
Mixer indices start at 0, Pattern/Playlist at 1. Add `arrangement` when needed.

Use `start_seconds/end_seconds` or unambiguous `start_tick/end_tick` for the actual
question. Native playback precedes cropping, preserving control history.
`encoding:"mp3"` preserves WAV and creates a smaller copy. `--reuse OLD/preview.json`
reuses a matching native render for another crop/encoding. A protected task
checks its own matching native render automatically when you give it a new
output directory. Check `native_render_reused`. Use `--fresh` for a deliberate
second render or after changing external plugin-managed resources.
`--session SESSION` captures only an owned
worker's unsaved changes; never address the unrelated user instance.

## Listen and decide

For a text-only chat, share the audio file and use the signal evidence that
addresses the question. On a supported audio route in DSH, call `attach_audio`.

```json
{
  "preview_manifest": "E:/music/listen-01/preview.json",
  "question": "Which line is easiest to follow, and where does a competing part obscure it? Give timestamps and evidence against that diagnosis."
}
```

After the actual main response, call `audio_receipt`:

```json
{"assessment":"My audible observations and remaining uncertainty.","output_file":"E:/music/listen-01/listening.json"}
```

Ask for observed problems, what works, uncertainty, and counterevidence. Avoid
"Is this now beautiful, perfectly blended and ready?" A listener may disagree
with the hypothesis. User taste outranks its opinion.

It can also misidentify instruments or reverse A/B. Check factual claims against
the addressed artifacts, controlled edit and relevant signal evidence. Record
contradictions without rewriting the receipt; suspend that preference instead of
letting confident prose override the experiment. Use one narrower diagnostic
only if the unresolved distinction changes the next decision, not a request for
reassurance. Sample RMS cannot independently rank musical preference.

For two useful versions use `reference_manifest` and optional artifact IDs. This
sends clip A and B; it does not apply loudness matching. When comparing timbre at
fixed MIDI, `sound-design compare` produces constant-gain PCM-RMS-matched previews:
pass the same `comparison.json` twice and IDs `A:context` / `B:context` (or both
solo). RMS equality is not perceived-loudness equality. Arbitrary references may
have different windows, arrangements or levels; report those confounds.

Save each exact receipt to a new `output_file`. Use it directly with
`sound-design report --listening FILE` or production evidence. Reuse a receipt
when the audio and decision remain the same; do not call again merely for a more
positive answer or to reformat JSON. Existing output paths reject before network.

The receipt records listener/model/request ID, question, audio and manifest SHA,
source/conversion, comparison conditions and transmitted time coverage.
`agent_received_audio_directly:false` means the main chat got observations, not
audio. Attribute the opinion; do not say you directly heard it. Imported media is
not a native FL render. Technical readiness is not an aesthetic quality score.

For a whole-track conclusion cover the relevant sections and transitions; a single
22-second window cannot establish the other minutes or ten-repeat fatigue. A full
file sent still does not prove attention to every moment. Failed/unsupported calls
remain `not_performed`: keep the audio, use relevant signal evidence, and state
what remains unheard. Do not install an audio model merely to avoid reporting this.
