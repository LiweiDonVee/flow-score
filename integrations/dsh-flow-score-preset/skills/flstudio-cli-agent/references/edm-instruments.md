# Warm, clear commercial Progressive House

Use this when the brief asks for energetic commercial EDM with smoother, more
musical tones. It is a design starting point, not a requirement to use 128 BPM,
sixteen bars or one instrument on every song. Read the user's references first.

Choose complementary musical roles: a recognisable lead phrase, a pluck/piano-like
onset or chord support, a focused bass and drums. Let the main phrase have an answer
and breathing space. Excess stacked FM, wide/detuned bass, continuous noise and
long releases can obscure the line; a lower master low-pass is not a universal fix.

## Scoped plugin choices

- **Sytrus** stays the deep adapter. A short modulator onset plus a stable carrier,
  velocity/register-dependent harmonics and a controlled release can retain attack
  while reducing brittle sustained partials. Judge this in the actual phrase.
- **FLEX** now exposes calibrated controls for Core Synths / LED Analogia and
  Mobile Synth Pluck / Synpluck Organic. Inspect exact pack/preset identity, then
  supply `expect_identity` and named controls/macros. Macros belong to that preset;
  envelope values multiply its envelope, not milliseconds. Hidden synthesis and
  arbitrary preset/pack loading remain outside the saved adapter.
- **GMS** has a calibrated Synth4 family: noise/mix, compact unison, amp ADSR,
  cutoff/key tracking and oscillator pitch/detune. Inspect its three WAV resources.
  A smaller stereo/unison footprint and sine support may suit bass; don't assume
  control raw values are cents, voice counts or Hz.
- **Surge XT String** adds two-string waveguide/excitation design through host
  controls. Burst excites a pluck; continuous excitation sustains it. The tested
  BurstNoise patch is bright and was not selected for the warm mix. Treat physical
  modelling as another mechanism, not proof of acoustic realism or better taste.

Use `plugin design-inspect` and current `sound-design support` before editing.
Candidate `generator_design` supports FLEX/GMS; the repository's
`examples/sound-design/edm` contains concrete requests. Native save/cold reopen and
solo/context audio are separate from parameter enumeration. A selected FLEX preset
may rename its channel: when capturing via an owned GUI, keep the ownership anchor
on a different stable channel; do not bypass an ownership rejection.

## Compare without flattening character

Keep actual MIDI/register/velocity and context fixed for a tone comparison. Use
sound-design compare for constant-gain RMS-matched listening copies; retain raw
audio. Reduced noise/filtering can lower gain, so a separately recorded level
compensation is not itself a timbre improvement. Match the musical role rather
than making every voice equally bright or wide. Preserve drop energy and melody.

A complete sound transfer includes channel gain. If the comparison is specifically
about timbre, restore the parent mix's recorded channel levels after a transfer
and verify them before rendering; whole-file RMS matching cannot repair a changed
lead-to-accompaniment balance. Intentional mix-level changes stay explicit.

Use attach_audio for the working model's direct comparison, then audio_receipt.
Ask which version has clearer phrasing, less unwanted roughness and better
foreground/background relationships, with timing and counterevidence. No preference
is valid. If the melody, voicing or arrangement is the problem, diagnose that layer
instead of endlessly adding effects.

FLEX packs, GMS waveforms and plugin binaries are external installed dependencies.
The native FLP retains complete editable state but does not redistribute a pack.
Saved `%FLStudioFactoryData%` channel paths resolve against an unambiguous installed
FL root during preparation; unknown/ambiguous paths must be explicitly rebound.

Primary manuals: [FLEX](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/FLEX.htm),
[GMS](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/GMS.htm),
[Surge XT](https://surge-synthesizer.github.io/manual-xt/). Local verified controls,
candidate requests and restoration evidence narrow those manuals' general scope.
