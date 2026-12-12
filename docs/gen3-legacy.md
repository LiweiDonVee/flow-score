# Score 1.0 interchange

Import into a new project. Keep the original JSON and the source audio. The project saves the validated original Score in `metadata.legacy_score`, including observations, native prosody, the original revision and parent, and selected readings. Its canonical SHA-256 covers Score content, independent of JSON whitespace. The audio assets remain references. Import does not copy, verify or render the audio files.

## Reading the projection

- The attached beat sets the sample rate. With no beat, specify `sample_rate_hz` or use 48,000 Hz. Both event endpoints round onto the sample grid. An onset without a duration and a span that rounds to zero samples stay in the original. See `unprojected_flow_ids` and the import issues.
- The saved rhyme profile and word reading indices determine the phonemes. Unknown words and unresolved syllable counts remain unresolved. A legacy syllable index only binds when the entire line resolves. A note shared by multiple flow slots stays unassigned in the editable projection because each note can have only one binding there.
- Each `pitch_curves` entry retains every offset and frequency. An editable note uses the nearest MIDI number at the initial pitch. Check `exact` before relying on that number. A glide or off-grid frequency can sound different in this projection. Use the original Score 1.0 tools to hear the complete curve. An out-of-range initial pitch has no editable note.
- For each observation the importer constructs a Gen 2 analysis attachment in memory. Its SHA-256 identifies those reconstructed JSON bytes. The recording has its own SHA-256. No new audio analysis runs on import.

## Exporting

Use the Gen 3 project to retain edit history, and the portable Gen 3 JSON for one revision and its metadata. Exporting an untouched projection to Score 1.0 recovers the original validated Score. Compatible edits create a child of that original. A project created without an original Score exports at legacy revision zero. The `legacy_identity_scope` advisory explains why stable word, syllable and binding IDs do not travel through Score 1.0.

If export returns `exported: false`, inspect `issues`. No destination JSON is written. For example, resolve beat-relative spans to explicit sample spans, supply matching analysis attachments on import, or correct incomplete original bindings with the legacy tools. Shortening a note past a saved pitch point will not crop the curve automatically. Keep the original revision when deliberately replacing a curve with a new MIDI pitch.
