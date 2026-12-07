import {createHash} from 'node:crypto'
import * as fs from 'node:fs/promises'
import path from 'node:path'

const gen2ScoreFields = {
  'gen2-analyze': 'document',
  'gen2-adopt': 'document',
  'gen2-revise': 'document',
  'gen2-plan': 'document',
  'gen2-render': 'plan',
  'gen2-handoff': 'plan',
}
const operations = [
  'capabilities', 'schema', 'new', 'validate', 'set-clock', 'analyze',
  'prosody-config', 'analyze-prosody', 'export-prosody', 'grid', 'seed-flow',
  'seed-melody', 'align', 'check', 'compare', 'revise', 'write', 'compare-rhyme',
  'find-rhymes', 'search-lyrics', 'rank-candidates', 'suggest-lyrics',
  'model-status', 'render', 'singing-plan', 'singing-render', 'diffsinger-input', 'evaluate',
  'gen2-new', ...Object.keys(gen2ScoreFields),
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

function gen2From(saved, field, candidate) {
  const result = saved?.result ?? saved
  if (candidate !== undefined) {
    if (field !== 'document') throw Error('A Gen 2 render plan has no revision candidate index')
    const item = result?.candidates?.[candidate]
    if (item?.status !== 'eligible' || !item.document) {
      throw Error('Choose an eligible Gen 2 revision candidate index')
    }
    return {value: item.document, pins: item}
  }
  if (result?.[field] !== undefined) return {value: result[field], pins: result}
  if (field === 'document' && result?.candidates) throw Error('Select a Gen 2 revision with candidate')
  if (saved?.ok === false || result?.schema_version !== '2.0') {
    throw Error(`Choose a saved Gen 2 ${field} or its successful Flow Score response`)
  }
  return {value: result}
}

export function registerFlowTools({config = {}, resolveRuntime, tool, grant, serial, addressed, exists, mode,
  taskRoot, runProcess, includeHandoff = true}) {

  async function loadJson(g, file) {
    const absolute = await addressed(g, file)
    if (path.extname(absolute).toLowerCase() !== '.json') throw Error('Use an addressed JSON file')
    const bytes = await fs.readFile(absolute)
    return {absolute, bytes, data: JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, ''))}
  }

  async function newFile(g, file, extension) {
    const absolute = await addressed(g, file, true)
    if (path.extname(absolute).toLowerCase() !== extension) throw Error('Unexpected output file type')
    if (await exists(absolute)) throw Error('Output already exists. Choose a new candidate path.')
    return absolute
  }

  async function loadScore(g, args, field) {
    const {data: document} = await loadJson(g, args.score_file)
    const resolved = field ?? ((document.result ?? document).singing_score ? 'singing_score' : 'score')
    if (resolved === 'singing_score' && args.candidate !== undefined) throw Error('A singing score has no writing-candidate index')
    return scoreFrom(document, args.candidate, resolved)
  }

  async function loadGen2Score(g, args, request, field) {
    const {data} = await loadJson(g, args.score_file)
    const {value, pins} = gen2From(data, field, args.candidate)
    request[field] = value
    const pin = (name, source) => {
      if (request[name] === undefined && typeof pins?.[source] === 'string') request[name] = pins[source]
    }
    if (args.operation === 'gen2-adopt' || args.operation === 'gen2-revise') pin('base_sha256', 'document_sha256')
    if (field === 'plan') pin('plan_sha256', 'plan_sha256')
    if (args.operation === 'gen2-handoff') pin('revision_sha256', 'revision_sha256')
  }

  async function checkEmbeddedPath(g, file) {
    if (typeof file !== 'string' || !path.isAbsolute(file) ||
        (process.platform === 'win32' && !/^[a-z]:[\\/]/i.test(file))) {
      throw Error('Attached audio must use a fully qualified absolute path in the protected workspace.')
    }
    if (path.relative(file, await addressed(g, file)) !== '') {
      throw Error('Attached audio must use its canonical protected path.')
    }
  }

  async function checkGen2Paths(g, operation, request) {
    for (const clock of [request.clock, request.document?.clock, request.plan?.clock]) {
      if (clock?.beat?.path != null) await checkEmbeddedPath(g, clock.beat.path)
    }
    const takes = request.document?.takes ?? request.takes
    if (Array.isArray(takes)) {
      for (const take of takes) {
        if (take?.audio?.path != null) await checkEmbeddedPath(g, take.audio.path)
      }
    }
    if (operation === 'gen2-revise' && Array.isArray(request.alternatives)) {
      for (const alternative of request.alternatives) {
        if (!Array.isArray(alternative?.edits)) continue
        for (const edit of alternative.edits) {
          if (edit?.op === 'set_clock' && edit.value?.beat?.path != null) {
            await checkEmbeddedPath(g, edit.value.beat.path)
          }
        }
      }
    }
    if (operation === 'gen2-adopt' && request.analysis_path != null) {
      const {absolute, data, bytes} = await loadJson(g, request.analysis_path)
      // Check the same pinned bytes that gen2-adopt will read again.
      if (createHash('sha256').update(bytes).digest('hex') !== request.analysis_sha256) {
        throw Error('Observation attachment does not match analysis_sha256')
      }
      await checkEmbeddedPath(g, data?.observation?.audio?.path)
      request.analysis_path = absolute
    }
    if (operation === 'gen2-handoff' && request.render_receipt?.audio?.path != null) {
      await checkEmbeddedPath(g, request.render_receipt.audio.path)
    }
  }

  const fileParameters = {
    score_file: {type: 'string', description: 'Addressed Score, singing score, Gen 2 document or plan, or a saved response containing one.'},
    candidate: {type: 'integer', minimum: 0, description: 'Optional zero-based eligible candidate index in a saved write, revise or gen2-revise response.'},
  }

  tool({
    name: 'flow_score',
    description: 'Run the installed Flow Score CLI with its normal JSON request. Call schema for an operation schema. In shared use, capabilities also reports the protected task root for relative paths. Use save_as for a new response file. Gen 2 keeps lyrics, Flow, melody, take observations and render plans separate. Use score_file to continue a saved document or plan and receipt_file with gen2-handoff to verify a saved Gen 2 render. Legacy Score and singing score operations are also available. rank-candidates supports explicit local Basalt Gemma and Qwen4 scoring. Render dry, sample-aligned WAVs with formant or SoulX-Singer. Model-backed commands use local cached weights only.',
    parameters: {type: 'object', additionalProperties: false, required: ['operation'], properties: {
      operation: {enum: operations},
      request: {type: 'object', additionalProperties: true, properties: {
        scoring_backend: {type: 'string', enum: ['mumble-rhyme', ...basaltRankBackends],
          description: 'For rank-candidates. Select Basalt explicitly to score supplied candidates. Omit to use Mumble Rhyme.'},
      }},
      save_as: {type: 'string', description: 'Optional new .json path in this task output tree.'},
      receipt_file: {type: 'string', description: 'For gen2-handoff, open an addressed saved gen2-render response in place of request.render_receipt.'},
      ...fileParameters,
    }},
    timeoutMs: 310000,
    execute: async (args, exec) => {
      const {operation} = args
      if (!operations.includes(operation)) throw Error('Choose an enabled Flow Score operation')
      const runtimeConfig = resolveRuntime ? await resolveRuntime() : config
      const executable = runtimeConfig.flowExecutable ?? process.env.FLOW_SCORE_EXECUTABLE
      const mumble = runtimeConfig.mumbleExecutable ?? process.env.FLOW_SCORE_MUMBLE_EXECUTABLE
      if (!executable || !path.isAbsolute(executable)) {
        throw Error('Configure the absolute installed Flow Score CLI path in the trusted runtime settings or FLOW_SCORE_EXECUTABLE.')
      }
      const g = await grant(exec.agent)
      return serial(g.sessionId, async () => {
        const request = {...args.request}
        if (args.candidate !== undefined && !args.score_file) throw Error('candidate requires score_file')
        const gen2 = operation.startsWith('gen2-')
        const gen2Field = gen2ScoreFields[operation]
        const singingRender = operation === 'singing-render'
        const basaltRank = operation === 'rank-candidates' && basaltRankBackends.includes(request.scoring_backend)
        if (args.score_file) {
          if (gen2 && !gen2Field) throw Error('gen2-new takes a new song request')
          const field = gen2Field ?? (singingRender ? 'singing_score' : 'score')
          if (request[field] !== undefined) throw Error('Supply request.' + field + ' or score_file')
          if (gen2Field) await loadGen2Score(g, args, request, field)
          else request[field] = await loadScore(g, args, field)
        }
        if (args.receipt_file !== undefined) {
          if (operation !== 'gen2-handoff') throw Error('receipt_file requires gen2-handoff')
          if (request.render_receipt !== undefined) throw Error('Supply request.render_receipt or receipt_file')
          const {data} = await loadJson(g, args.receipt_file)
          request.render_receipt = data?.result ?? data
        }
        for (const field of readFields) {
          if (request[field] != null) request[field] = await addressed(g, request[field])
        }
        if (gen2) {
          await checkGen2Paths(g, operation, request)
        } else {
          for (const clock of [request.clock, request.score?.clock, request.singing_score?.clock]) {
            if (clock?.beat?.path) {
              if (!path.isAbsolute(clock.beat.path)) throw Error('Use set-clock to bind a protected absolute beat path.')
              await addressed(g, clock.beat.path)
            }
          }
        }
        const render = operation === 'render'
        const gen2Render = operation === 'gen2-render'
        if (render && request.backend !== undefined && request.backend !== 'formant') {
          throw Error('This local preset enables the built-in formant preview. DiffSinger input export is available.')
        }

        const artifactField = operation === 'gen2-analyze' ? 'analysis_path' : 'output_path'
        const artifactExtension = render || singingRender || gen2Render ? '.wav' : '.json'
        let responseFile
        if (args.save_as || request[artifactField] != null) {
          await taskRoot(g, exec.agent)
          if (args.save_as) responseFile = await newFile(g, args.save_as, '.json')
          if (request[artifactField] != null) {
            request[artifactField] = await newFile(g, request[artifactField], artifactExtension)
            if (responseFile && path.relative(responseFile, request[artifactField]) === '') {
              throw Error(`save_as and ${artifactField} require separate new paths`)
            }
            await fs.mkdir(path.dirname(request[artifactField]), {recursive: true})
          }
          if (responseFile) await fs.mkdir(path.dirname(responseFile), {recursive: true})
        }

        const writableMode = mode(exec.agent) !== 'read-only'
        const hasTaskRoot = await exists(g.root)
        const cwd = hasTaskRoot ? await addressed(g, g.root) : g.workspace
        if (hasTaskRoot && path.relative(g.root, cwd) !== '') throw Error('Task root alias changed')
        const runtime = writableMode && hasTaskRoot ? await addressed(g, '.runtime', true) : undefined
        if (runtime) await fs.mkdir(runtime, {recursive: true})
        const env = {...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
          HF_HUB_OFFLINE: '1', TRANSFORMERS_OFFLINE: '1', HF_HUB_DISABLE_IMPLICIT_TOKEN: '1',
          ...(runtime ? {TEMP: runtime, TMP: runtime, NUMBA_CACHE_DIR: runtime} : {}),
        }
        for (const key of ['FLOW_SCORE_MUMBLE_EXECUTABLE', 'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN']) delete env[key]
        if (mumble && path.isAbsolute(mumble)) env.FLOW_SCORE_MUMBLE_EXECUTABLE = mumble
        const argv = [operation, '--input', '-']
        if (responseFile) argv.push('--output', responseFile)
        const killTree = singingRender || basaltRank || (gen2Render && request.backend === 'soulx-singer')
        const result = await runProcess(argv, {cwd, env}, exec.signal,
          {executable, input: JSON.stringify(request), killTree})
        if (result.interrupted || ![0, 2].includes(result.exit_code)) throw Error('Flow Score exited before returning a complete response')

        if (responseFile && (await exists(responseFile))) {
          if (result.exit_code === 0 && (await fs.stat(responseFile)).size > maxInline) {
            return {ok: true, saved_as: responseFile, [artifactField]: request[artifactField] ?? null,
              detail: gen2 ? 'Full structured response saved in the protected workspace.'
                : 'Full structured response saved. Use score_file to reuse the saved score.'}
          }
          const {data} = await loadJson(g, responseFile)
          return {...data, saved_as: responseFile}
        }
        return JSON.parse(result.stdout)
      })
    },
  })

  if (!includeHandoff) return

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
        const {data: report} = await loadJson(g, args.preview_receipt)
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
