# Command recipes

Set the executable once:

```powershell
$fl = Join-Path $env:USERPROFILE '.local\bin\flstudio.exe'
```

## Inspect and checkpoint

```powershell
& $fl project inspect --input song.flp --summary
& $fl project snapshot --input song.flp --focus project --focus channels --budget 8000 --output state.json
& $fl project snapshot --input song.flp --focus mixer --focus playlist --budget 10000 --since state.json
& $fl project validate --input song.flp
```

## Build or edit a saved copy

```powershell
& $fl project build --request beat.json --output beat-01.flp
& $fl project edit --input beat-01.flp --request mix.json --output beat-02.flp
& $fl project diff --before beat-01.flp --after beat-02.flp
& $fl project validate --input beat-02.flp
```

## Edit a Playlist passage

```powershell
& $fl playlist list --project beat-02.flp --arrangement 0 --pattern 'FILL 1B'
& $fl playlist list --project beat-02.flp --arrangement 0 --from-bar 48 --to-bar 49
& $fl playlist edit --project beat-02.flp --request fill.json --output beat-03.flp --expect-sha256 SOURCE_SHA256
```

Use the clip's original `clip_index` or its unique `instance_id` from the
same arrangement and source hash. The following `fill.json` adds a duplicate
at the start of bar 48.

```json
[{"arrangement":0,"clip_index":31,"duplicate":true,"start_bar":48,"start_beat":1,"track":1}]
```

Playlist bars, beats and tracks are one-based. Queries match intersecting clips
and the end bound is exclusive. Use `--from-tick`, `--to-tick` and
`start_tick` when the saved meter is ambiguous. Check `applied` in the edit
receipt and use `selection.next_offset` to continue a scoped page.

## Render, checkpoint and measure actual PCM

```powershell
& $fl render wav --project beat-02.flp --output beat-02.wav --receipt beat-02-render.json
& $fl audio inspect --input beat-02.wav
& $fl audio loudness --input beat-02.wav --output beat-02-loudness.json
```

If you have a production workfile, add `--state production.json` to register
the receipt before export. Use a new output directory when recropping in
protected mode. The task checks for a matching native WAV automatically.

## Author or record automation

Saved-project curve editing does not need a running FL window:

```powershell
& $fl automation list --project beat-02.flp
& $fl automation edit --project beat-02.flp --channel 0 --points points.json --output beat-03.flp
& $fl automation create --project beat-03.flp --request curve.json --output beat-04.flp
```

Automation point positions are **local beats in the source clip**. At constant
tempo, a point plays at `clip.start_tick / PPQ + point.position_beats -
clip.source_window.start`; the Automation source window is reported in beats.
When moving an excerpt to beat0, preserve its original automation source window
or translate the points by the excerpt offset. Moving only its Pattern does not
move the linked curves. `playlist edit` takes `source_start_tick` in ticks, even
for an Automation Clip. Confirm the target's saved IID, active notes, clip mute,
enabled Playlist track and selected arrangement before comparing audio.

For `channel_pitch`, first use an unmistakable held-note change on the **actual
sounding channel**, then test the intended small gestures. On the calibrated
native Sampler control with `range_raw:[0,12800]`, 0.5 is neutral and0.45 is
approximately−480cents. This is a scoped calibration, not a universal plugin
parameter scale. A saved/read-back curve alone does not prove a pitch effect;
render a dry single voice and inspect an interval that actually contains it.

For real-time sampling in an owned worker:

```powershell
& $fl session start --project song.flp --output-dir work-session
& $fl recording prepare --session work-session\session.json --pattern 1 --job work-session\recording.json
& $fl recording start --job work-session\recording.json --request recording-plan.json
& $fl recording status --job work-session\recording.json
& $fl recording verify --job work-session\recording.json
& $fl session save --session work-session\session.json --output recorded.flp
```

The recording plan chooses `clock` (`seconds` or `ticks`) and a target such as
`tempo`, `channel_volume`, `channel_pan`, `mixer_volume`, `generator_param`, or
`effect_param`. A cancelled recording is partial until `verify` says otherwise.

## Discover and apply plugin or mixer state

```powershell
& $fl plugin presets --plugin Sytrus --search bass
& $fl sytrus params --project beat-02.flp --channel 0
& $fl plugin params --project beat-02.flp --track 0 --slot 9
```

Use the saved FX recipe below for request shapes. Preserve unknown plugin bytes and
use an explicit new output path.

### 混音和母带的效果链

先用 `project snapshot --focus mixer` 读回目标 Mixer 轨及占用槽，用 `plugin presets --kind effect --plugin ... --search default` 找已安装的 `.fst` 文件。`mixer` 负责推子、静音、路由和发送。效果器由 `project edit` 根对象的 `fx_chains` 指定。

下面适用于 Master 为 0、人声轨为 8，且两轨原效果链为空的工程。将示例里的 `.fst` 路径换成实际查询结果。

```json
{
  "fx_chains": [
    {"track": 8, "slots": [{"slot": 0, "preset": "C:/FL/Patches/Effects/Fruity Parametric EQ 2/Default.fst"}]},
    {"track": 0, "slots": [{"slot": 0, "preset": "C:/FL/Patches/Effects/Fruity Limiter/Default.fst"}]}
  ],
  "plugin_params": [{"track": 8, "slot": 0, "param": "band1.gain", "value_raw": -200}]
}
```

`slots` 是该轨要保存的完整链。保留已有槽时将它们逐个写入，例如 `{"slot":1,"copy_from":{"track":8,"slot":1}}`。先做预混并留峰值余量，再另存母带候选。`plugin params` 可查保存参数名和单位，EQ 增益是 centidB，Limiter 的 `native_raw` 应以渲染读数校准。

```powershell
& $fl project edit --input song.flp --request fx.json --output master-candidate.flp
& $fl project snapshot --input master-candidate.flp --focus mixer
& $fl plugin params --project master-candidate.flp --track 0 --slot 0
& $fl render wav --project master-candidate.flp --output master-candidate.wav --receipt master-candidate-render.json
& $fl audio loudness --input master-candidate.wav
```

用新的候选 FLP、WAV 和回执路径。重开工程核对效果器与参数，再对整曲 WAV 核对 integrated LUFS、true peak 和时长。试听等响 A/B 使用同一份伴奏，对照与母带导出分别计量。

## Owned live worker

```powershell
& $fl session start --project song.flp --output-dir work-session
$session = 'work-session\session.json'
& $fl live --session $session status
& $fl live --session $session query --command cli_capabilities
& $fl session save --session $session --output live-checkpoint.flp
& $fl session stop --session $session
```

Use `session screenshot` followed by `session input` only for a worker started by
the CLI. Re-read or save after input; never infer a successful FL operation from a
submitted key or click.
