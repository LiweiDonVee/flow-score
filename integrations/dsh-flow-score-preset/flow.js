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
const gen3Create = ['gen3-new', 'gen3-import']
const gen3Append = ['gen3-revise', 'gen3-propose', 'gen3-adopt']
const gen3Outputs = {
  'gen3-render': ['output_path', '.wav'],
  'gen3-export': ['output_path', '.json'],
  'gen3-analyze': ['analysis_path', '.json'],
}
const operations = [
  ...gen3Create, ...gen3Append, ...Object.keys(gen3Outputs),
  'gen3-inspect', 'gen3-history', 'gen3-assess', 'gen3-compare', 'gen3-compile', 'gen3-assets', 'gen3-handoff',
  'capabilities', 'schema', 'new', 'validate', 'set-clock', 'analyze',
  'prosody-config', 'analyze-prosody', 'export-prosody', 'grid', 'seed-flow',
  'seed-melody', 'align', 'check', 'compare', 'revise', 'write', 'compare-rhyme',
  'find-rhymes', 'search-lyrics', 'rank-candidates', 'suggest-lyrics',
  'model-status', 'render', 'singing-plan', 'singing-render', 'diffsinger-input', 'evaluate',
  'gen2-new', ...Object.keys(gen2ScoreFields),
]
const readFields = ['audio_path', 'beat_path', 'profile_path']
const basaltRankBackends = ['basalt-gemma4-12b', 'basalt-gemma4-26b', 'basalt-qwen4-35b-a3b-nvfp4']
const scoringBackend = {
  type: 'string', enum: ['auto', 'gemma4-e2b-rap', 'mumble-rhyme', ...basaltRankBackends], default: 'auto',
  description: 'Candidate scoring only. auto follows local settings (English rap: gemma4-e2b-rap). Select mumble-rhyme for legacy model scoring. Basalt is available only on rank-candidates and gen3-propose. Report errors without silently switching backends.',
}
const maxInline = 128 * 1024

function gen3Summary(request, result) {
  const {base_sha256, ready, summary, candidates} = result
  // DSH enforces lossless JSON, so absent fields cannot be returned as undefined.
  const defined = row => Object.fromEntries(Object.entries(row).filter(([, value]) => value !== undefined))
  return defined({
    project_path: request.project_path,
    revision_sha256: result.revision_sha256 ?? request.revision_sha256,
    base_sha256,
    backend: result.target?.backend ?? request.backend,
    mode: result.mode ?? result.target?.mode ?? request.mode,
    ready, summary,
    candidates: candidates?.map(({id, status, revision_sha256}) => defined({id, status, revision_sha256})),
  })
}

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

  async function prepareGen3(g, agent, operation, request) {
    if (!request.project_path) throw Error('Gen 3 requires request.project_path, for example song.flow.sqlite')
    const creating = gen3Create.includes(operation)
    if (creating || gen3Append.includes(operation) || gen3Outputs[operation]) await taskRoot(g, agent)
    // Apply the stricter task-output boundary even to read-only database queries.
    const project = await addressed(g, request.project_path, true)
    if (!project.toLowerCase().endsWith('.flow.sqlite') ||
        path.relative(project, path.resolve(g.root, request.project_path)) !== '') {
      throw Error('Use a canonical .flow.sqlite path in this task output tree')
    }
    const info = await exists(project)
    if (creating && info) throw Error('Project already exists. Choose a new .flow.sqlite file.')
    if (!creating && (!info?.isFile() || info.nlink !== 1)) throw Error('Expected an existing single-link project file')
    // SQLite can consult adjacent files without their paths appearing in the request.
    for (const suffix of ['-journal', '-wal', '-shm']) {
      if (await exists(project + suffix)) throw Error('SQLite sidecar present. Close or recover this project before use.')
    }
    if (creating) await fs.mkdir(path.dirname(project), {recursive: true})
    request.project_path = project
    const inputs = new Set()
    async function attachment(file) {
      const {absolute, data} = await loadJson(g, file)
      inputs.add(absolute)
      return {absolute, data}
    }
    // Imported documents and edits may contain nested audio references. Validate them
    // here, but do not grant read access until an operation actually needs that audio.
    async function validateReferences(value) {
      if (!value || typeof value !== 'object') return
      if (value.beat?.path != null) await checkEmbeddedPath(g, value.beat.path)
      if (value.audio?.path != null) await checkEmbeddedPath(g, value.audio.path)
      for (const item of Object.values(value)) {
        if (item && typeof item === 'object') await validateReferences(item)
      }
    }
    if (operation === 'gen3-new' && request.beat_path != null) inputs.add(request.beat_path)
    if (operation === 'gen3-analyze' && request.audio_path != null) inputs.add(request.audio_path)
    if (operation === 'gen3-import') {
      const source = await attachment(request.source_path)
      request.source_path = source.absolute
      await validateReferences(source.data)
      if (Array.isArray(request.analysis_paths)) {
        const analyses = []
        for (const file of request.analysis_paths) {
          const item = await attachment(file)
          await validateReferences(item.data)
          analyses.push(item.absolute)
        }
        request.analysis_paths = analyses
      }
    }
    if (operation === 'gen3-adopt' || operation === 'gen3-handoff') {
      const adopting = operation === 'gen3-adopt'
      const field = adopting ? 'analysis_path' : 'receipt_path'
      const {absolute, data} = await attachment(request[field])
      request[field] = absolute
      const audio = adopting ? data?.observation?.audio : (data?.result ?? data)?.audio
      await checkEmbeddedPath(g, audio?.path)
      inputs.add(audio.path)
    }
    await validateReferences(request)
    return inputs
  }

  const fileParameters = {
    score_file: {type: 'string', description: 'Addressed Score, singing score, Gen 2 document or plan, or a saved response containing one.'},
    candidate: {type: 'integer', minimum: 0, description: 'Optional zero-based eligible candidate index in a saved write, revise or gen2-revise response.'},
  }

  tool({
    name: 'flow_score',
    description: 'Execute the requested Flow Score operation through this tool. Start new songs with Gen 3. Example: {"operation":"gen3-new","request":{"project_path":"draft.flow.sqlite","id":"draft","lyrics":[{"id":"line","text":"Supplied line"}]}}. Keep project_path and the returned revision_sha256 for edits. Continue an eligible candidate by its revision_sha256. gen3-history lists revisions. gen3-render uses a new output_path and optional save_as for the receipt used by gen3-handoff. For gen2-new, supply request.id (a unique string). Optional request.lyrics is an array whose entries each have string id and text. For example: {"operation":"gen2-new","request":{"id":"draft-1","lyrics":[{"id":"line-1","text":"Supplied line"}]},"save_as":"draft-1.json"}. save_as belongs beside operation and request and names a new file. For another operation, call schema with request.command set to its name when its input is unclear. In shared use, capabilities also reports the protected task root for relative paths. Use save_as for a new response file. Gen 2 keeps lyrics, Flow, melody, take observations and render plans separate. Use score_file to continue a saved document or plan and receipt_file with gen2-handoff to verify a saved Gen 2 render. Legacy Score and singing score operations are also available. With English rap enabled, rank-candidates, gen3-propose (supplied) and legacy write (provided) default to local Gemma 4 E2B LoRA scoring. This scorer never generates text. Render dry, sample-aligned WAVs with formant or SoulX-Singer. Model-backed commands use local cached weights only.',
    parameters: {type: 'object', additionalProperties: false, required: ['operation'], properties: {
      operation: {enum: operations},
      request: {type: 'object', additionalProperties: true,
        description: 'The selected operation input. gen3-new requires project_path and id. gen2-new requires id. Both accept lyrics as an array of {id, text}. schema uses command to select an operation.',
        properties: {
        project_path: {type: 'string', description: 'Gen 3 project in this task, e.g. draft.flow.sqlite. Use a new path for gen3-new and gen3-import.'},
        revision_sha256: {type: 'string', description: 'Use the exact revision hash from the selected response or eligible candidate.'},
        scoring_backend: scoringBackend,
        use_model: {type: 'boolean', description: 'rank-candidates: set false and omit scoring_backend and model_scores for rules alone.'},
        use_model_for_ranking: {type: 'boolean', description: 'Legacy write with source="provided": omit for local defaults, false for rules only. Set scoring_backend here in request.'},
        options: {type: 'object', additionalProperties: true, description: 'gen3-propose: select a word range and supply source="supplied" and texts for existing candidates.', properties: {
          scoring_backend: scoringBackend,
          use_model_for_ranking: {type: 'boolean', description: 'Omit for local defaults. Set true for model scoring. For rules alone, use false with supplied texts, no backend and no model_scores.'},
        }},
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
        const gen3 = operation.startsWith('gen3-')
        if (gen3 && (args.score_file !== undefined || args.candidate !== undefined || args.receipt_file !== undefined)) {
          throw Error('Gen 3 uses request.project_path, revision_sha256 and, for handoff, receipt_path')
        }
        if (args.candidate !== undefined && !args.score_file) throw Error('candidate requires score_file')
        const gen2 = operation.startsWith('gen2-')
        const gen2Field = gen2ScoreFields[operation]
        const singingRender = operation === 'singing-render'
        const modelRank = (operation === 'rank-candidates' && request.use_model !== false && request.model_scores == null) ||
          (operation === 'write' && request.use_model_for_ranking !== false)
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
        let inputs
        if (gen3) {
          inputs = await prepareGen3(g, exec.agent, operation, request)
        } else if (gen2) {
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

        const [artifactField, artifactExtension] = gen3Outputs[operation] ?? [
          operation === 'gen2-analyze' ? 'analysis_path' : 'output_path',
          render || singingRender || gen2Render ? '.wav' : '.json',
        ]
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
        if (gen3) {
          // The CLI checks its own file reads against this per-invocation list,
          // including references loaded from an existing SQLite revision.
          env.FLOW_SCORE_ALLOWED_INPUTS = '[]'
          if (operation === 'gen3-render' || operation === 'gen3-handoff') {
            const {project_path, revision_sha256} = request
            const assets = await runProcess(['gen3-assets', '--input', '-'], {cwd, env}, exec.signal,
              {executable, input: JSON.stringify({project_path, revision_sha256})})
            if (assets.interrupted || ![0, 2].includes(assets.exit_code)) throw Error('Unable to verify project assets')
            const response = JSON.parse(assets.stdout)
            if (!response.ok) return response
            const beat = response.result.beat_path
            if (beat != null) {
              await checkEmbeddedPath(g, beat)
              inputs.add(beat)
            }
          }
          env.FLOW_SCORE_ALLOWED_INPUTS = JSON.stringify([...inputs])
        }
        const argv = [operation, '--input', '-']
        if (responseFile) argv.push('--output', responseFile)
        const killTree = singingRender || modelRank || operation === 'gen3-propose' ||
          ((gen2Render || operation === 'gen3-render') && request.backend === 'soulx-singer')
        const result = await runProcess(argv, {cwd, env}, exec.signal,
          {executable, input: JSON.stringify(request), killTree})
        if (result.interrupted || ![0, 2].includes(result.exit_code)) throw Error('Flow Score exited before returning a complete response')

        if (responseFile && (await exists(responseFile))) {
          if (result.exit_code === 0 && (await fs.stat(responseFile)).size > maxInline) {
            const compact = gen3 ? gen3Summary(request, (await loadJson(g, responseFile)).data.result) : undefined
            return {ok: true, saved_as: responseFile, [artifactField]: request[artifactField] ?? null,
              ...(compact && {result: compact}),
              detail: gen2 || gen3 ? 'Full structured response saved in the protected workspace.'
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
