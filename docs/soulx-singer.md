# Optional local SoulX-Singer

Use `singing-plan` to convert selected lyric-aligned melody notes from a Flow Score, or supply a `singing_score` directly to `singing-render`. The standalone score uses BPM, meter, duration or a beat reference, PPQ, integer note starts and lengths, MIDI pitches, and English lyric syllables. Silence comes from gaps between notes. A note can continue the preceding syllable on a different pitch with `continuation: true`.

`singing-plan` uses the existing lyric-to-melody links. It derives all sung timing and pitch from the selected melody events. Select discrete notes if the source Score contains speech contours or alternate melodies. The default pitch projection requires a constant semitone pitch. Choose `pitch_projection: "initial-midi"` to explicitly use the nearest MIDI pitch to each event's first point and report affected events. Overlaps and ambiguous lyric links are rejected. The receipt includes tick rounding and pitch projection. Start from the [standalone example](../examples/singing-render.json) to work directly in notes.

## Install the optional renderer

Flow Score runs the checkpoint in a separate local Python environment. This is the verified dependency combination on Windows with CUDA, and can coexist with the normal Flow Score installation.

1. Check out [the pinned SoulX-Singer code](https://github.com/Soul-AILab/SoulX-Singer/tree/81aeb3ae772c70093c3de74dc23c92d983801ae4). Install FFmpeg locally.
2. In a separate Python 3.10 virtual environment, install PyTorch `2.8.0` and torchaudio `2.8.0` from the appropriate [PyTorch CUDA index](https://pytorch.org/get-started/previous-versions/). The RTX 5080 build used the `cu128` index.
3. Install the inference dependencies in that environment.

   ```text
   numpy==1.26.4 scipy==1.15.3 librosa==0.11.0 soundfile==0.13.1
   omegaconf==2.3.0 transformers==4.41.2 accelerate==1.11.0
   ```

4. Obtain `model.pt` from [the fixed Hugging Face revision](https://huggingface.co/Soul-AILab/SoulX-Singer/tree/40493ad90286056c7a9095035164434a79daa8c9). Its SHA-256 is `447eaf41f91a6b6659d55e9ec3c9b809221724fb8592aebaec35a23751a5b500`. The written-note mode uses this single checkpoint.
5. Supply a local config file at `~/.flow-score/soulx.json` or set `FLOW_SCORE_SOULX_CONFIG` to its absolute path. Paths are supplied by the local operator. A file with a UTF-8 BOM is accepted.

   ```json
   {
     "python": "D:/synthesis/soulx-env/Scripts/python.exe",
     "source_dir": "D:/synthesis/SoulX-Singer",
     "checkpoint": "D:/synthesis/weights/model.pt",
     "ffmpeg": "D:/tools/ffmpeg/bin/ffmpeg.exe",
     "max_window_sec": 30
   }
   ```

   FFmpeg can also resolve through PATH. The default 30-second limit applies to each generated window. The host can adjust the limit for its resources. `flow-score capabilities` checks config paths. One real render verifies CUDA, model loading and the sample clock.

## Render and use the WAV

```powershell
flow-score singing-render --input examples/singing-render.json --output preview-receipt.json
```

The matching MCP tool is `flow_score_singing_render`. Send the same request under `request`. `flow_score_singing_plan` accepts an existing Score and optional `melody_ids`. In DSH, save a plan and pass it back as `score_file` to `singing-render`. [DSH preset installation](../integrations/dsh-flow-score-preset/README.md)

- `reference` selects an upstream English example. `en_target` uses the second reference and is the preview default. `en_prompt` selects the first reference. Prompts can carry both voice color and performance qualities.
- `grouping` defaults to `continuous`. Use `phrases` for explicitly marked consecutive note groups. Continuous singing keeps context across written pauses. Very short notes can fall below the model's phoneme-frame capacity, and the operation reports the affected note.
- `steps`, `cfg`, and `seed` can be selected independently. Defaults are 32, 3.0, and 2407. The inference uses score mode with the target pitches fixed at the requested MIDI values and automatic transposition disabled. The model generates articulation, phrasing and acoustic F0.
- The dry mono PCM24 WAV starts at sample zero and keeps the score's full duration. If a beat is attached, the WAV uses that beat's sample count and rate. For a standalone clock, the default export rate is 44.1 kHz. The output report lists the 20 ms conditioning grid, actual MIDI frame counts and a signal-based estimate at each note midpoint. Listening remains a separate check. The DSH `flow_handoff` tool maps the same sample zero onto an FL Studio Playlist tick.

All inference inputs and audio remain local. The external SoulX-Singer source, examples and weights are obtained separately under their upstream terms.
