# Find a useful local resource, then expand only that item

Use this when the installed palette is too narrow or a migrated collection is
available. Keep Sytrus as the deep design instrument; selecting a resource is a
starting point, not a replacement for composition or sound design.

With protected tools, call `workspace_files status` for the Host catalog and
read-only sources. Then use `flstudio` with an argument array, without executable
or `--catalog`:

```json
{"args":["library","search","--type","audio","--query","rhodes","--limit","8"]}
```

Inspect a few IDs, audition only plausible choices, and import the winner with
`workspace_files {"action":"import","asset_id":"ID","name":"keys.wav"}`.
Use its returned task copy. Parent and sound child have separate writable roots;
neither may rebuild the catalog or edit the source collection. An ordinary CLI
call supplies `--catalog PATH`; the local configured path is in the preset.

`library inspect --id ID` gives selected SHA256/media/preset evidence.
`library audition --id ID --seconds 8 --output-dir NEW` returns a preview manifest;
send it with `attach_audio` when the actual main route supports direct listening.
Queued, analysed, heard and chosen remain different states. Narrow by source,
role or query, use `next_offset`; don't enumerate thousands of names.

For MIDI, first `midi inspect --asset ID`. Map source track/MIDI channel (0-based)
to the exact FL pattern (1-based)/channel (0-based) using the mapping in
`docs/midi-import.md`. Import to a new FLP with `--mapping JSON`, deliberate
`--tempo source|project`, and a new `--report`. The default rejects lost
expression; `notes-only` explicitly accepts a partial result. Place the pattern
in the Playlist, check actual register/instrument and render. A drum MIDI for
Kontakt is not automatically mapped to the right samples in another instrument.

`plugin inventory --search NAME` only discovers files. `plugin controls --project
FLP --channel N` or `--track T --slot S --output-dir NEW` observes a private host
load and bounds returned controls. Use `--search` or `--start` to expand, not a
full parameter dump. `v` is normalized and `s` is the plugin's display. Use cold
canonical values for repeatable discrete/nonlinear controls. Generic host writes
via sound-design candidates do not establish hidden Learn/sidechain support.

Current local content: lofi/emo drums and one-shots, MIDI from lofi/Factory2,
legacy 3x Osc and Sytrus FST. Kontakt/NOIRE files are content only until engine
setup is complete; don't block independent work or request account login again.
FLEX `.preset` name lists do not establish pack installation. Retain selected
source IDs/hashes in the workfile, never a raw entire-library listing.
