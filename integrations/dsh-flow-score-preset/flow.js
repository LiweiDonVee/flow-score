import * as fs from 'node:fs/promises'
import path from 'node:path'

const operations = [
  'capabilities', 'schema', 'new', 'validate', 'set-clock', 'analyze',
  'prosody-config', 'analyze-prosody', 'export-prosody', 'grid', 'seed-flow',
  'seed-melody', 'align', 'check', 'compare', 'revise', 'write', 'compare-rhyme',
  'find-rhymes', 'search-lyrics', 'rank-candidates', 'suggest-lyrics',
  'model-status', 'render', 'singing-plan', 'singing-render', 'diffsinger-input', 'evaluate',
]
const readFields = ['audio_path', 'beat_path', 'profile_path']
const basaltRankBackends = ['basalt-gemma4-12b', 'basalt-gemma4-26b', 'basalt-qwen4-35b-a3b-nvfp4']
const maxInline = 128 * 1024

function scoreFrom(document, candidate, field = "score") {
  const result = document.result ?? document
  if (candidate !== undefined) {
    const item = result.candidates?.[candidate]
    if (!item?.score || item.accepted === false || item.eligible === false) {
      throw Error('Choose a candidate index that has an eligible Score')
    }
    return item.score
  }
  return result[field] ?? result
}

export function registerFlowTools({config, tool, grant, serial, addressed, exists, mode, taskRoot, runProcess}) {
  const executable = config.flowExecutable ?? process.env.FLOW_SCORE_EXECUTABLE
  const mumble = config.mumbleExecutable ?? process.env.FLOW_SCORE_MUMBLE_EXECUTABLE

  async function loadJson(g, file) {
    const absolute = await addressed(g, file)
    if (path.extname(absolute).toLowerCase() !== '.json') throw Error('Use an addressed JSON file')
    return JSON.parse((await fs.readFile(absolute, 'utf8')).replace(/^\uFEFF/, ''))
  }

  async function newFile(g, file, extension) {
    const absolute = await addressed(g, file, true)
    if (path.extname(absolute).toLowerCase() !== extension) throw Error('Unexpected output file type')
    if (await exists(absolute)) throw Error('Output already exists. Choose a new candidate path.')
    return absolute
  }

  async function loadScore(g, args, field) {
    const document = await loadJson(g, args.score_file)
    const resolved = field ?? ((document.result ?? document).singing_score ? 'singing_score' : 'score')
    if (resolved === 'singing_score' && args.candidate !== undefined) throw Error('A singing score has no writing-candidate index')
    return scoreFrom(document, args.candidate, resolved)
  }

  const fileParameters = {
    score_file: {type: 'string', description: 'Addressed Score, singing score, or saved Flow Score response, resolved in the protected workspace.'},
    candidate: {type: 'integer', minimum: 0, description: 'Optional zero-based candidate index in the saved write or revise response.'},
  }

  tool({
    name: 'flow_score',
    description: 'Run the installed Flow Score CLI with its normal JSON request. Call schema for an operation schema. Use score_file to continue an existing Score and save_as for a new response file. rank-candidates can explicitly score supplied lyrics with a local Basalt Gemma or Qwen4 backend. render writes a dry formant WAV. singing-plan compiles selected melody notes and singing-render writes a dry local SoulX-Singer WAV from MIDI notes and English syllables. Both WAVs start at sample zero. Model-backed commands use local cached weights only.',
    parameters: {type: 'object', additionalProperties: false, required: ['operation'], properties: {
      operation: {enum: operations},
      request: {type: 'object', additionalProperties: true, properties: {
        scoring_backend: {type: 'string', enum: ['mumble-rhyme', ...basaltRankBackends],
          description: 'For rank-candidates. Select Basalt explicitly to score supplied candidates. Omit to use Mumble Rhyme.'},
      }},
      save_as: {type: 'string', description: 'Optional new .json path in this task output tree.'},
      ...fileParameters,
    }},
    timeoutMs: 310000,
    execute: async (args, exec) => {
      if (!executable || !path.isAbsolute(executable)) {
        throw Error('Set FLOW_SCORE_EXECUTABLE to the absolute installed Flow Score CLI path before starting DSH.')
      }
      const g = await grant(exec.agent)
      return serial(g.sessionId, async () => {
        const request = {...args.request}
        if (args.candidate !== undefined && !args.score_file) throw Error('candidate requires score_file')
        const singingRender = args.operation === 'singing-render'
        const basaltRank = args.operation === 'rank-candidates' && basaltRankBackends.includes(request.scoring_backend)
        if (args.score_file) {
          const field = singingRender ? 'singing_score' : 'score'
          if (request[field] !== undefined) throw Error('Supply request.' + field + ' or score_file')
          request[field] = await loadScore(g, args, field)
        }
        for (const field of readFields) {
          if (request[field] != null) request[field] = await addressed(g, request[field])
        }
        for (const clock of [request.clock, request.score?.clock, request.singing_score?.clock]) {
          if (clock?.beat?.path) {
            if (!path.isAbsolute(clock.beat.path)) throw Error('Use set-clock to bind a protected absolute beat path.')
            await addressed(g, clock.beat.path)
          }
        }
        const render = args.operation === 'render'
        if (render && request.backend !== undefined && request.backend !== 'formant') {
          throw Error('This local preset enables the built-in formant preview. DiffSinger input export is available.')
        }

        let responseFile
        if (args.save_as || request.output_path != null) {
          await taskRoot(g, exec.agent)
          if (args.save_as) responseFile = await newFile(g, args.save_as, '.json')
          if (request.output_path != null) {
            request.output_path = await newFile(g, request.output_path, render || singingRender ? '.wav' : '.json')
            if (responseFile?.toLowerCase() === request.output_path.toLowerCase()) {
              throw Error('save_as and output_path require separate new paths')
            }
            await fs.mkdir(path.dirname(request.output_path), {recursive: true})
          }
          if (responseFile) await fs.mkdir(path.dirname(responseFile), {recursive: true})
        }

        const writableMode = mode(exec.agent) !== 'read-only'
        const cwd = (await exists(g.root)) ? g.root : g.workspace
        const runtime = writableMode && cwd === g.root ? path.join(g.root, '.runtime') : undefined
        if (runtime) await fs.mkdir(runtime, {recursive: true})
        const env = {...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
          HF_HUB_OFFLINE: '1', TRANSFORMERS_OFFLINE: '1', HF_HUB_DISABLE_IMPLICIT_TOKEN: '1',
          ...(runtime ? {TEMP: runtime, TMP: runtime, NUMBA_CACHE_DIR: runtime} : {}),
        }
        for (const key of ['FLOW_SCORE_MUMBLE_EXECUTABLE', 'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN']) delete env[key]
        if (mumble && path.isAbsolute(mumble)) env.FLOW_SCORE_MUMBLE_EXECUTABLE = mumble
        const argv = [args.operation, '--input', '-']
        if (responseFile) argv.push('--output', responseFile)
        const result = await runProcess(argv, {cwd, env}, exec.signal,
          {executable, input: JSON.stringify(request), killTree: singingRender || basaltRank})
        if (result.interrupted || ![0, 2].includes(result.exit_code)) throw Error('Flow Score exited before returning a complete response')

        if (responseFile && (await exists(responseFile))) {
          if (result.exit_code === 0 && (await fs.stat(responseFile)).size > maxInline) {
            return {ok: true, saved_as: responseFile, output_path: request.output_path ?? null,
              detail: 'Full structured response saved. Use score_file to reuse the saved score.'}
          }
          return {...await loadJson(g, responseFile), saved_as: responseFile}
        }
        return JSON.parse(result.stdout)
      })
    },
  })

  tool({
    name: 'flow_handoff',
    description: 'Translate a Score or singing-score clock into a constant-tempo FL Playlist placement. Supply the actual FL project PPQ and the destination tick for Score WAV sample zero. Retains the downbeat separately and reports sub-tick rounding, meter and duration. Optionally check a saved render receipt for its sample origin.',
    parameters: {type: 'object', additionalProperties: false, required: ['score_file', 'ppq'], properties: {
      ...fileParameters,
      ppq: {type: 'integer', minimum: 1, maximum: 9600},
      score_zero_tick: {type: 'integer', minimum: 0, default: 0},
      preview_receipt: {type: 'string'},
    }},
    execute: async (args, exec) => {
      const g = await grant(exec.agent)
      const score = await loadScore(g, args)
      const {bpm, downbeat_sec, meter_numerator, meter_denominator, beat, duration_sec} = score.clock ?? {}
      if (!Number.isFinite(bpm) || bpm <= 0 || !Number.isFinite(downbeat_sec) ||
          !Number.isInteger(meter_numerator) || meter_numerator < 1 ||
          ![1, 2, 4, 8, 16, 32].includes(meter_denominator)) {
        throw Error('Set an explicit tempo, meter and downbeat before FL handoff')
      }
      const placement = args.score_zero_tick ?? 0
      const ticksPerSecond = args.ppq * bpm / 60
      const downbeatTick = placement + downbeat_sec * ticksPerSecond
      const duration = beat ? beat.frames / beat.sample_rate_hz : duration_sec
      let audio
      if (args.preview_receipt) {
        const report = await loadJson(g, args.preview_receipt)
        audio = (report.result ?? report).audio
        if (!audio || audio.start_sec !== 0 || (beat && audio.beat_sha256 !== beat.sha256) ||
            !Number.isFinite(duration) || Math.abs(audio.frames / audio.sample_rate_hz - duration) > 1 / audio.sample_rate_hz) {
          throw Error('Preview receipt does not match the Score clock or beat')
        }
        await addressed(g, audio.path)
      }
      const length = Number.isFinite(duration) ? duration * ticksPerSecond : null
      const ticksPerBar = args.ppq * meter_numerator * 4 / meter_denominator
      return {status: 'verified', bpm, meter: [meter_numerator, meter_denominator], ppq: args.ppq,
        ticks_per_bar: ticksPerBar, bar_is_whole_ticks: Number.isInteger(ticksPerBar),
        sample_zero_tick: placement, reference_downbeat_sec: downbeat_sec,
        reference_downbeat_tick: downbeatTick, nearest_fl_downbeat_tick: Math.round(downbeatTick),
        downbeat_rounding_ms: (Math.round(downbeatTick) - downbeatTick) * 1000 / ticksPerSecond,
        length_tick: length === null ? null : Math.round(length),
        length_rounding_ms: length === null ? null : (Math.round(length) - length) * 1000 / ticksPerSecond,
        duration_sec: duration ?? null, dry_audio: audio ?? null,
        placement_check: 'Confirm destination tempo and meter, no unintended time stretching, and sample-zero placement in saved Playlist.'
      }
    },
  })
}
