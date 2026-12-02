# Beatmaking alongside commercial EDM

Use the user's requested style. Improvements to Progressive House do not replace
the beatmaking workflow. Migrated one-shots, playable keys and small melodic MIDI
phrases expand the palette; use [resource discovery](resource-library.md).

Establish the musical centre: motif/chords, bass relationship and groove. Check
register and note lengths before processing. Drum choice, rests, accent and
placement create a groove; adding more hats is not a universal improvement.
Judge a representative pattern in context before extending the arrangement.

- Select a few complementary drum sources by role, audition, copy only winners.
  Keep an ID/hash record so a replacement does not silently change later renders.
- Measure a pitched sample when its root matters (`audio analyze --purpose
  pitch`); a filename is a hint. Verify actual Sampler playback. Root settings,
  channel pitch, Slide and MIDI key are different controls.
- Preserve velocity and deliberate timing. Standard MIDI import has explicit
  stream mapping and loss policy; it does not transfer another sampler's key map.
- Balance kick/808 by role, envelope, register and timing. Sidechain is an option,
  not an automatic effect for every beat. Never silently rewrite the motif to
  hide a sound-design failure.
- Keep edited sources and original performance recoverable. Render the real
  loop, inspect silence/clipping, listen directly where supported and save a
  meaningful production checkpoint. Signal scores alone cannot choose a groove.

Sonible EQ/Comp/Limit/Reverb add bounded host-controlled options, not automatic
mix approval. Learn/unmasking needs a real captured reference and verified routing;
an Intensity knob by itself does not prove that a masking problem was solved.
