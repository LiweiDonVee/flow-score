import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {createHash, randomBytes} from 'node:crypto'
import {readFile, writeFile, stat, link, unlink, symlink, copyFile} from 'node:fs/promises'
import path from 'node:path'
import {setTimeout as delay} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'

const phase = process.argv[2]
assert.ok(['legacy', 'song', 'soulx', 'surface', 'switch', 'gen3', 'reopen'].includes(phase))
const app = path.resolve(process.argv[3])
const archive = path.resolve(process.argv[4])
const cli = path.resolve(process.argv[5])
const delivery = path.dirname(fileURLToPath(import.meta.url))
const lab = path.dirname(delivery)
const work = path.join(lab, 'isolated')
const home = path.join(work, 'dsh-home')
const profile = 'flow-gen3-upgrade'
const installed = path.join(home, 'profiles', profile, 'node_modules', 'dsh-flow-score-preset')
const workspace = path.join(delivery, 'fixture-workspace')
const receipts = path.join(delivery, 'receipts')
const preset = 'flow-score-production'
const runner = path.join(app, 'DeepSeek Harness.exe')
const entry = path.join(app, 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh-desktop-host', 'lib', 'cli.js')
const runtimeFile = path.join(home, 'flow-score-production', 'runtime.json')
const json = async file => JSON.parse((await readFile(file, 'utf8')).replace(/^\uFEFF/, ''))
const write = (file, object) => writeFile(file, JSON.stringify(object, null, 2) + '\n')
const digest = async file => createHash('sha256').update(await readFile(file)).digest('hex')
const artifactReceipt = async file => ({path: file, sha256: await digest(file), bytes: (await stat(file)).size})
const manifest = await json(path.join(installed, 'package.json'))
assert.equal(path.resolve((await json(runtimeFile)).flowExecutable), cli)
const secret = randomBytes(32).toString('hex')
const patch = path.join(work, 'verify-' + phase + '.json')
const verification = {id: 'flow-score-verification', name: path.join(delivery, 'host-probe.mjs').replaceAll('\\', '/')}
const generalPreset = {
  id: 'fixture-other-preset', name: '@deepseek-ai/dsh-agent-preset',
  config: {id: 'flow-check-general', name: 'Fixture General', plugins: []},
}
const guardedPreset = {
  id: 'fixture-restricted-preset', name: '@deepseek-ai/dsh-agent-preset',
  config: {id: 'flow-check-restricted', name: 'Fixture Restricted', plugins: [
    {id: 'fixture-guard', name: 'dsh-flow-score-preset/guard', config: {allowedTools: [], requiredTools: []}},
  ]},
}
await write(patch, [
  ...['session-title-llm', 'llm-deepseek', 'llm-deepseek-account', 'llm-pi-ai', 'tool-executor-ptc', 'web-search-deepseek']
    .map(id => ({id, disabled: true})),
  {id: 'agent-default-model', config: {provider: 'flow-verification', model: 'tool-call-only'}},
  {insert: [verification, ...[generalPreset, guardedPreset]]},
])
const allowed = ['PATH', 'Path', 'PATHEXT', 'SystemRoot', 'WINDIR', 'ProgramFiles', 'ProgramW6432',
  'ProgramFiles(x86)', 'ProgramData', 'ComSpec']
const env = Object.fromEntries(allowed.filter(key => process.env[key] !== undefined).map(key => [key, process.env[key]]))
Object.assign(env, {
  ELECTRON_RUN_AS_NODE: '1', DSH_HOME: home, DSH_AGENTS_HOME: path.join(work, 'dsh-agents'), DSH_TELEMETRY_DISABLED: '1',
  USERPROFILE: path.join(work, 'os-home'), APPDATA: path.join(work, 'os-home', 'AppData', 'Roaming'),
  LOCALAPPDATA: path.join(work, 'os-home', 'AppData', 'Local'),
  TEMP: path.join(work, 'tmp'), TMP: path.join(work, 'tmp'), TMPDIR: path.join(work, 'tmp'),
  FLOW_VERIFY_WORKSPACE: workspace, FLOW_VERIFY_SECRET: secret, NO_PROXY: '127.0.0.1,localhost',
})
if (phase === 'soulx') env.FLOW_SCORE_SOULX_CONFIG = path.resolve(process.argv[7])

const child = spawn(runner,
  ['--expose-internals', entry, '--profile', profile, '--patch', patch, '--no-open', '--host', '127.0.0.1', '--port', '0'],
  {env, cwd: workspace, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']})
let logs = '', closed = false, origin, cookie
const redact = text => text.replace(/([?&#](?:token|key)=)[^\s"'<>]+/giu, '$1[REDACTED]').replaceAll(secret, '[REDACTED]')
for (const stream of [child.stdout, child.stderr]) stream.setEncoding('utf8').on('data', value => { logs += value })
const exited = new Promise(resolve => {
  child.on('error', error => { logs += '\n' + error.message })
  child.on('close', code => { closed = true; resolve(code) })
})
async function api(action, args = {}) {
  const response = await fetch(origin + '/api/flow-score-verification', {
    method: 'POST', headers: {origin, cookie, 'x-verification': secret, 'content-type': 'application/json'},
    body: JSON.stringify({action, ...args}),
    signal: AbortSignal.timeout(args.arguments?.operation === 'gen3-render' ? 330000 : 60000),
  })
  const message = await response.text()
  assert.ok(response.ok, redact(message).slice(0, 3000))
  return JSON.parse(message).result
}
async function call(name, args, expectedSession) {
  const result = await api('call', {name, arguments: args})
  assert.equal(result.sessionId, expectedSession)
  assert.ok(!result.output.isError, JSON.stringify(result.output).slice(0, 2600))
  return result.output.value
}
async function flow(args, id) { return call('flow_score', args, id) }
async function expectAbsent(file) {
  assert.equal(await stat(file).then(() => 'exists', error => error.code), 'ENOENT')
}
function checkProduction(surface, root) {
  assert.equal(surface.declaredPreset, preset)
  assert.equal(surface.rootFlowTool, root)
  assert.equal(surface.usesRootTool, false)
  assert.equal(surface.tools.filter(name => name === 'flow_score').length, 1)
  assert.deepEqual(new Set(surface.tools), new Set(['workspace_files', 'flstudio', 'flow_score', 'flow_handoff', 'skill']))
}
function checkGeneral(surface) {
  assert.equal(surface.rootFlowTool, true)
  assert.equal(surface.usesRootTool, true)
  assert.equal(surface.tools.filter(name => name === 'flow_score').length, 1)
  assert.ok(!surface.tools.some(name => ['flstudio', 'workspace_files', 'flow_handoff'].includes(name)))
}
async function writeFixtureBeat(file) {
  const rate = 16000, frames = 19200
  const wav = Buffer.alloc(44 + 2 * frames)
  wav.write('RIFF', 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(2 * rate, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34)
  wav.write('data', 36); wav.writeUInt32LE(2 * frames, 40)
  for (const start of [800, 8800, 16800]) {
    for (let i = 0; i < 2000; i++) {
      const code = Math.round(12000 * Math.sin(Math.PI * i / 2000) * Math.sin(2 * Math.PI * 115 * i / rate))
      wav.writeInt16LE(code, 44 + 2 * (start + i))
    }
  }
  await writeFile(file, wav)
}

try {
  let url
  for (let i = 0; i < 240 && !closed; i++) {
    url = /http:\/\/127\.0\.0\.1:\d+\/\?token=[^\s]+/.exec(logs)?.[0]
    if (url) break
    await delay(150)
  }
  assert.ok(url, redact(logs).slice(-3000))
  origin = new URL(url).origin
  const auth = await fetch(url, {redirect: 'manual', signal: AbortSignal.timeout(12000)})
  cookie = auth.headers.getSetCookie().map(item => item.split(';', 1)[0]).join('; ')
  assert.ok(cookie)
  const fixture = await json(path.join(delivery, 'legacy-fixture.json'))
  const evidence = {host: runner, entry, profile, bundle: manifest.version, package: await artifactReceipt(archive), cli}

  if (phase === 'soulx') {
    assert.equal(manifest.version, '0.3.0-local.2')
    const source = path.resolve(process.argv[6])
    const source_sha256 = await digest(source)
    const source_path = path.join(workspace, 'source-song.json')
    await copyFile(source, source_path)
    const general = await api('create')
    checkGeneral(general)
    assert.equal(general.declaredPreset, 'standard')
    const id = general.sessionId
    const project_path = 'song.flow.sqlite'
    const report = path.join(receipts, 'soulx.json')
    const runs = []
    let root, revision_sha256, expected
    async function invoke(operation, request, save_as) {
      const value = await flow({operation, request, save_as}, id)
      assert.equal(value.ok, true, operation + ' ' + JSON.stringify(value.error ?? value.status))
      if (!save_as) return value.result
      assert.equal(value.saved_as, path.join(root, save_as))
      const saved = await json(value.saved_as)
      assert.equal(saved.ok, true)
      return saved.result
    }
    for (const shared of [true, false]) {
      const scope = shared ? general : await api('select', {preset})
      if (!shared) checkProduction(scope, true)
      assert.equal(scope.sessionId, id)
      assert.equal((await api('permission', {preset: 'workspace-write'})).sandbox, 'workspace-write')
      for (const op of ['gen3-compile', 'gen3-render', 'gen3-handoff']) assert.ok(scope.operationNames.includes(op))
      const prior = process.argv[9]
      let oldVersion
      if (prior) {
        await write(runtimeFile, {flowExecutable: path.resolve(prior)})
        oldVersion = (await invoke('capabilities')).version
        await write(runtimeFile, {flowExecutable: cli})
      }
      const cap = await flow({operation: 'capabilities'}, id)
      assert.equal(cap.ok, true)
      assert.equal(cap.result.singing.status, 'paths_configured')
      assert.notEqual(oldVersion, cap.result.version)
      if (shared) {
        root = cap.task_root
        const imported = await invoke('gen3-import', {project_path, source_path, source_sha256})
        assert.equal(imported.counts.notes, 243)
        revision_sha256 = imported.revision_sha256
      } else {
        assert.equal((await call('workspace_files', {action: 'status'}, id)).task_root, root)
      }
      const schema = await invoke('schema', {command: 'gen3-compile'}, scope.declaredPreset + '-schema.json')
      assert.equal(schema.command, 'gen3-compile')
      assert.ok(!schema.request.required.includes('soulx'))
      const request = {project_path, revision_sha256, mode: 'score', backend: 'soulx-singer'}
      const plan = await invoke('gen3-compile', request, scope.declaredPreset + '-compile.json')
      assert.equal(plan.runtime_status, 'paths_configured')
      assert.equal(plan.revision_sha256, revision_sha256)
      assert.equal(plan.summary.note_count, 243)
      expected ??= {schema, plan}
      assert.deepEqual(schema, expected.schema)
      assert.equal(plan.effect_sha256, expected.plan.effect_sha256)
      runs.push({scope, oldVersion, core: cap.result.version, request, settings: plan.settings, ready: plan.ready,
        runtime: plan.runtime_status, summary: plan.summary, effect_sha256: plan.effect_sha256})
    }
    const result = {...evidence, runs, source_sha256, project: await artifactReceipt(path.join(root, project_path)),
      llmRequests: 0, render: null}
    assert.equal(await digest(source), source_sha256)
    assert.equal(await digest(source_path), source_sha256)
    await write(report, result)
    const properties = expected.schema.request.$defs.SoulXOptions.properties
    assert.equal(properties.grouping.default, 'auto')
    assert.equal(properties.short_notes.default, 'compact')
    for (const run of runs) {
      assert.equal(run.settings.grouping, 'auto')
      assert.equal(run.settings.short_notes, 'compact')
      assert.equal(run.summary.compact_note_count, 28)
      assert.equal(run.summary.error_count, 0)
      assert.equal(run.ready, true)
      assert.match(run.effect_sha256, /^[a-f0-9]{64}$/)
    }
    if (process.argv[8] === 'render') {
      const expected_effect_sha256 = expected.plan.effect_sha256
      const render = await invoke('gen3-render', {...runs[1].request, expected_effect_sha256,
        output_path: 'dry.wav'}, 'render.json')
      assert.equal(render.effect_sha256, expected_effect_sha256)
      assert.equal(render.execution.input_notes.length, 243)
      assert.deepEqual(render.execution.input_notes.filter(n => n.compact).map(n => n.id), expected.plan.compact_note_ids)
      assert.ok(render.execution.input_notes.every(n => n.frames === n.matching_frames && n.ordered_phones > 0))
      assert.equal(render.audio.sha256, await digest(path.join(root, 'dry.wav')))
      assert.ok(render.audio.rms_linear > 0)
      const handoff = await invoke('gen3-handoff', {project_path, revision_sha256, receipt_path: 'render.json',
        ppq: 96, zero_tick: 0}, 'handoff.json')
      assert.equal(handoff.status, 'assets_verified')
      assert.equal(handoff.effect_sha256, expected_effect_sha256)
      assert.equal(handoff.dry.asset.sha256, render.audio.sha256)
      result.render = {audio: render.audio, device: render.execution.device, handoff}
      await write(report, result)
    }
    console.log('DSH SoulX', process.argv[8], 'passed', id, report)
  } else if (phase === 'song') {
    assert.equal(manifest.version, '0.3.0-local.2')
    const source = path.resolve(process.argv[6])
    const stage = path.resolve(process.argv[7])
    const expected = await json(path.join(stage,'verification.json'))
    const original = await digest(source)
    assert.equal(original,expected.input_sha256)
    assert.equal(expected.cli_mcp_equal.filter(row=>row.operation==='revise').length,2)
    const copied = path.join(workspace,'source-song.json')
    await copyFile(source,copied)
    assert.equal(await digest(copied),original)
    const general = await api('create')
    checkGeneral(general)
    const id = general.sessionId
    const project_path = 'song.flow.sqlite'
    async function invoke(op,req) {
      const response = await flow({operation:'gen3-'+op,request:{project_path,...req}},id)
      assert.equal(response.ok,true,op+' '+JSON.stringify(response.error ?? response.status))
      return response.result
    }
    async function enableWrite() {
      assert.equal((await api('permission',{preset:'workspace-write'})).sandbox,'workspace-write')
    }
    await enableWrite()
    const capabilities = await flow({operation:'capabilities'},id)
    const imported = await invoke('import',{source_path:copied,source_sha256:original})
    let hash = imported.revision_sha256
    const rounds = []
    const presets = [general]
    for (const index of [1,2]) {
      if(index===2) {
        const production = await api('select',{preset})
        checkProduction(production,true)
        presets.push(production)
        await enableWrite()
        assert.equal((await call('workspace_files',{action:'status'},id)).task_root,capabilities.task_root)
      }
      const round = await json(path.join(stage,'round-'+index+'.json'))
      assert.equal(hash,round.request.revision_sha256)
      assert.ok(round.request.scope.length)
      assert.equal(round.request.backend,'formant')
      const actual = await invoke('revise',{...round.request,project_path,revision_sha256:hash})
      assert.deepEqual(actual,round.result)
      const keep = actual.candidates.find(c=>c.status==='eligible')
      assert.equal(keep.scope.status,'pass')
      assert.equal(keep.scope.outside_before,keep.scope.outside_after)
      if(index===1) assert.ok(actual.candidates.some(c=>c.status==='rejected'&&c.failures.includes('outside_scope')))
      const next = keep.revision_sha256
      rounds.push({base:hash,next,scope:round.request.scope,unchanged:keep.scope.outside_before,fullResultMatches:true,
        candidates:actual.candidates.map(({id,status,failures})=>({id,status,failures}))})
      hash = next
    }
    const history = await invoke('history',{})
    assert.equal(history.total,3)
    assert.equal(history.revisions[0].revision_sha256,hash)
    const readback = await invoke('inspect',{revision_sha256:hash,occurrence_ids:rounds[1].scope})
    const finalPitch = readback.occurrences[0].notes[0].midi_pitch
    assert.equal(finalPitch,expected.versions[2].midi_pitch)
    // Resume an exported revision in a new project, with no access to its original database.
    const snapshot = path.join(workspace,'continuation.song.json')
    await copyFile(path.join(stage,'v2.song.json'),snapshot)
    const branch = 'continuation.flow.sqlite'
    const resume = await invoke('import',{project_path:branch,source_path:snapshot,
      source_sha256:expected.versions[2].song_export_sha256})
    assert.equal(resume.revision_sha256,hash)
    const second = await json(path.join(stage,'round-2.json'))
    const restore = await invoke('revise',{...second.request,project_path:branch,revision_sha256:hash,
      alternatives:[{id:'restore-pitch',edits:[{op:'set_pitch',note_id:expected.note_id,
        midi_pitch:expected.versions[0].midi_pitch}]}]})
    const child = restore.candidates[0]
    assert.equal(child.status,'eligible')
    assert.equal(child.scope.outside_before,child.scope.outside_after)
    assert.equal(child.diff.unchanged_counts.melody,242)
    const reopened = await invoke('history',{project_path:branch})
    assert.equal(reopened.total,2)
    assert.equal(reopened.revisions[0].parent_revision_sha256,hash)
    assert.deepEqual(await invoke('history',{}),history)
    assert.equal(await digest(source),original)
    assert.equal(await digest(copied),original)
    await write(path.join(receipts,'song.json'),{...evidence,sessionId:id,core:capabilities.result.version,sourceHash:original,sourceUnchanged:true,
      project:await artifactReceipt(path.join(capabilities.task_root,project_path)),presets,history,rounds,final:hash,
      finalPitch,counts:imported.counts,portableFork:{parent:hash,revision:child.revision_sha256,
        originalHistoryUnchanged:true,otherNotes:child.diff.unchanged_counts.melody},modelRequests:0})
    console.log('Full song readback across presets passed',hash)
  } else if (phase === 'legacy') {
    assert.equal(manifest.version, '0.1.7-local.1')
    const fresh = await api('create')
    checkGeneral(fresh)
    const scoped = await api('select', {preset})
    checkProduction(scoped, true)
    const sessionId = scoped.sessionId
    assert.equal((await api('permission', {preset: 'workspace-write'})).sandbox, 'workspace-write')
    const capabilities = await flow({operation: 'capabilities'}, sessionId)
    const grant = await call('workspace_files', {action: 'status'}, sessionId)
    const original = await flow({operation: 'new', request: fixture.score, save_as: 'legacy-score.json'}, sessionId)
    assert.equal(original.ok, true)
    const score = path.join(grant.task_root, 'legacy-score.json')
    assert.equal(path.resolve(original.saved_as), score)
    assert.equal((await json(score)).result.score.schema_version, '1.0')
    const v2 = await flow({operation: 'gen2-new', request: await json(path.join(delivery,'gen2-fixture.json')), save_as:'gen2.json'}, sessionId)
    assert.equal(v2.ok,true, JSON.stringify(v2))
    assert.equal(v2.result.document.schema_version,'2.0')
    const rank = await flow({operation: 'rank-candidates', request: fixture.rank}, sessionId)
    assert.equal(rank.ok, true)
    await write(path.join(receipts, 'legacy.json'), {...evidence, sessionId, scoped, score: await artifactReceipt(score),
      v2: await artifactReceipt(v2.saved_as), rank: rank.result, core: capabilities.result.version})
    console.log('Gen1 + Gen2 saved in real DSH session', sessionId, capabilities.result.version)
  } else if (phase === 'switch') {
    const general = await api('create')
    const first = await api('select',{preset})
    const restricted = await api('select',{preset:'flow-check-restricted'})
    const again = await api('select',{preset})
    const status = await api('call',{name:'workspace_files',arguments:{action:'status'}})
    await write(path.join(receipts,'switch-'+(again.tools.length ? 'restored' : 'blocked')+'.json'),{...evidence,general,first,restricted,again,status})
    console.log(first.tools,restricted.tools,again.tools,status.output.isError)
    assert.equal(restricted.tools.length,0)
    checkProduction(again,true)
    assert.equal(status.output.value.status,'verified')
  } else if (phase === 'surface') {
    const general = await api('create')
    checkGeneral(general)
    const production = await api('select',{preset})
    checkProduction(production,true)
    const skill = await call('skill',{name:'flow-score-production'},production.sessionId)
    await write(path.join(receipts,'surface.json'),{...evidence,general,production,skillKeys:Object.keys(skill),skillName:skill.name,contentIncludesGen3:JSON.stringify(skill).includes('gen3-new')})
    console.log('DSH host preset discovery',production.operationNames,skill.name,Object.keys(skill))
    assert.ok(general.operationNames.includes('gen3-revise'))
    assert.deepEqual(production.operationNames,general.operationNames)
    assert.equal(skill.name,'flow-score-production')
    assert.match(skill.content, /gemma4-e2b-rap/)
    for (const scope of [general, production]) {
      assert.deepEqual(scope.rankBackends, scope.proposalBackends)
      for (const backend of ['auto', 'gemma4-e2b-rap', 'mumble-rhyme']) assert.ok(scope.rankBackends.includes(backend))
    }
  } else if (phase === 'gen3') {
    assert.equal(manifest.version, '0.3.0-local.2')
    const legacy = await json(path.join(receipts,'legacy.json'))
    const reopened = await api('reopen',{sessionId:legacy.sessionId})
    checkProduction(reopened,true)
    const previous = legacy.sessionId
    const oldScore = await flow({operation:'validate',score_file:path.basename(legacy.score.path)},previous)
    const oldV2 = await flow({operation:'gen2-plan',request:{mode:'score'},score_file:path.basename(legacy.v2.path)},previous)
    assert.equal(oldScore.ok,true)
    assert.equal(oldV2.ok,true)
    const oldHandoff = await call('flow_handoff',{score_file:path.basename(legacy.score.path),ppq:96},previous)
    assert.equal(oldHandoff.length_tick,384)
    const ranked = await flow({operation:'rank-candidates',request:fixture.rank},previous)
    assert.deepEqual(ranked.result,legacy.rank)
    const general = await api('create')
    checkGeneral(general)
    const id = general.sessionId
    assert.notEqual(id,previous)
    const cap = await flow({operation:'capabilities'},id)
    const root = cap.task_root
    assert.ok(root.startsWith(workspace + path.sep))
    assert.ok(cap.result.operations.includes('gen3-new'))
    const permissions = async preset => assert.equal((await api('permission',{preset})).sandbox,preset)
    const project_path = 'draft/song.flow.sqlite'
    const project = path.join(root,project_path)
    const request = async (operation,req,extra={}) => flow({operation:'gen3-'+operation,request:{project_path,...req},...extra},id)
    const guards = {}, checks = []
    async function good(op,req,extra) {
      const reply = await request(op,req,extra)
      assert.equal(reply.ok,true,op+' '+JSON.stringify(reply).slice(0,1200))
      checks.push(op)
      return reply.result
    }
    async function denied(name,op,req,extra) {
      const reply = await request(op,req,extra)
      assert.equal(reply.status,'rejected',name+' '+JSON.stringify(reply).slice(0,1200))
      guards[name] = {code:reply.reason_code,error:reply.error}
    }
    const beat = path.join(workspace,'beat.wav')
    await writeFixtureBeat(beat)
    const song = {...await json(path.join(delivery,'gen2-fixture.json')),beat_path:beat}
    await permissions('read-only')
    await denied('readOnlyCreate','new',song)
    await expectAbsent(project)
    await permissions('workspace-write')
    await denied('outsideProject','new',{...song,project_path:path.join(workspace,'outside.flow.sqlite')})
    await denied('inputs','new',{...song,project_path:'inputs/a.flow.sqlite'})
    await denied('otherAgent','new',{...song,project_path:'agents/a.flow.sqlite'})
    await denied('foreignSession','history',{project_path:path.join(path.dirname(legacy.score.path),'a.flow.sqlite')})
    await denied('runtimeRead','new',{...song,beat_path:runtimeFile})
    await denied('invalidType','new',{...song,project_path:'a.json'})
    await denied('embeddedOutside','new',{...song,clock:{...song.clock,beat:{path:runtimeFile}}})
    await expectAbsent(project)
    const failed = await request('new',{lyrics:[]},{save_as:'draft.json'})
    assert.equal(failed.ok,false)
    await expectAbsent(path.join(root,'draft.json'))
    await expectAbsent(project)
    guards.retrySameSaveAs = failed.error.code
    const initial = await good('new',song,{save_as:'draft.json'})
    const base = initial.revision_sha256
    assert.match(base,/^[a-f0-9]{64}$/)
    assert.equal((await json(path.join(root,'draft.json'))).result.revision_sha256,base)
    const first = await digest(project)
    await denied('existing','new',song)
    await link(project,project+'.alias')
    try { await denied('hardlink','history',{}) } finally { await unlink(project+'.alias') }
    await link(beat,project+'-wal')
    try { await denied('sidecar','history',{}) } finally { await unlink(project+'-wal') }
    const alias = path.join(root,'alias')
    await symlink(path.dirname(project),alias,'junction')
    try { await denied('junction','history',{project_path:'alias/song.flow.sqlite'}) } finally { await unlink(alias) }
    const revision_sha256 = base
    const mode = 'score'
    const performance = {mode,backend:'formant'}
    const policy = {hard:[{id:'hold',kind:'keep_occurrences',fields:['start','duration','pronunciation']}]}
    const rev = (hash,pitch) => ({revision_sha256:hash,mode,policy,alternatives:[{id:'up',edits:[{op:'set_pitch',note_id:'note',midi_pitch:pitch}]}]})
    await permissions('read-only')
    assert.equal((await good('history',{})).total,1)
    await denied('readOnlyRevision','revise',rev(base,71))
    await denied('readOnlyRender','render',{revision_sha256,...performance,output_path:'discard.wav'})
    await denied('readOnlyReport','history',{},{save_as:'discard.json'})
    assert.equal(first,await digest(project))
    await permissions('workspace-write')
    const other = await api('select',{preset:'flow-check-general'})
    checkGeneral(other)
    await permissions('workspace-write')
    const revised = await good('revise',rev(base,71))
    const candidate = revised.candidates[0]
    assert.equal(candidate.status,'eligible',JSON.stringify(candidate).slice(0,1200))
    const production = await api('select',{preset})
    checkProduction(production,true)
    await permissions('workspace-write')
    const scopedRoot = await call('workspace_files',{action:'status'},id)
    assert.equal(scopedRoot.task_root,root)
    const second = (await good('revise',rev(candidate.revision_sha256,72))).candidates[0]
    assert.equal(second.status,'eligible')
    const pinned = {revision_sha256:second.revision_sha256}
    const timeline = []
    for (const [hash,pitch] of [[base,69],[candidate.revision_sha256,71],[second.revision_sha256,72]]) {
      const read = await good('inspect',{revision_sha256:hash,occurrence_ids:['link']})
      assert.equal(read.occurrences[0].notes[0].midi_pitch,pitch,JSON.stringify(read).slice(0,1200))
      timeline.push({hash,pitch})
    }
    const initialHistory = await good('history',{})
    assert.equal(initialHistory.total,3)
    assert.equal(initialHistory.revisions[0].parent_revision_sha256,candidate.revision_sha256)
    const long = await good('revise',{...rev(base,71),alternatives:Array.from({length:100},(_,i)=>({...rev(base,71).alternatives[0],id:'edit-'+i}))},{save_as:'batch.json'})
    const batchBytes = (await stat(path.join(root,'batch.json'))).size
    assert.ok(batchBytes>131072)
    assert.equal(long.candidates.length,100)
    assert.equal(long.revision_sha256,base)
    assert.equal(long.candidates[0].revision_sha256,candidate.revision_sha256)
    assert.equal(long.candidates[0].status,'eligible')
    assert.equal(long.candidates[0].id,'edit-0')
    assert.equal(long.mode,'score')
    assert.equal(long.project_path,project)
    assert.equal(long.candidates[0].diff,undefined)
    const longProject = 'large.flow.sqlite'
    const range = Array.from({length:96},(_,i)=>i)
    const many = await good('new',{project_path:longProject,id:'large',clock:{sample_rate_hz:16000,duration_samples:range.length*4800},lyrics:range.map(i=>({id:'l'+i,text:'go'})),melody:range.map(i=>({id:'m'+i,midi_pitch:69,timing:{kind:'samples',start_sample:i*4800,length_samples:4000}})),alignments:range.map(i=>({id:'a'+i,syllable_id:'l'+i+':w1:s1',note_ids:['m'+i]}))})
    const longPlan = await good('compile',{project_path:longProject,revision_sha256:many.revision_sha256,...performance,detailed:true},{save_as:'detailed.json'})
    const planBytes = (await stat(path.join(root,'detailed.json'))).size
    assert.ok(planBytes>131072)
    assert.equal(longPlan.ready,true)
    assert.equal(longPlan.summary.unit_count,range.length)
    assert.equal(longPlan.revision_sha256,many.revision_sha256)
    assert.equal(longPlan.mode,mode)
    assert.equal(longPlan.backend,'formant')
    assert.equal(longPlan.units,undefined)
    const compact = {batchBytes,planBytes,first:long.candidates[0],last:long.candidates.at(-1),summary:longPlan}
    const compare = await good('compare',{...pinned,mode,baseline_sha256:base})
    const assessment = await good('assess',{...pinned,mode,policy,baseline_sha256:base})
    assert.equal(assessment.eligible,true)
    assert.deepEqual(compare.diff.tracks.melody.changed_ids,['note'])
    const assets = await good('assets',pinned)
    assert.equal(path.resolve(assets.beat_path),beat)
    const plan = await good('compile',{...pinned,...performance})
    assert.equal(plan.ready,true)
    const preview = {...pinned,...performance,output_path:'demo.wav'}
    await denied('outsideOutput','render',{...preview,output_path:path.join(workspace,'out.wav')})
    await denied('artifactCollision','export',{...pinned,format:'gen3',output_path:'copy.json'},{save_as:'copy.json'})
    const render = await good('render',preview,{save_as:'render.json'})
    const audio = path.join(root,'demo.wav')
    const data = await readFile(audio)
    assert.equal(data.toString('ascii',0,4),'RIFF')
    assert.ok(data.some((byte,index)=>index>=44&&byte!==0))
    assert.equal(render.audio.frames,song.clock.duration_samples)
    assert.equal(render.audio.sample_rate_hz,song.clock.sample_rate_hz)
    assert.equal(render.audio.sha256,await digest(audio))
    await denied('existingWav','render',preview)
    const place = {...pinned,receipt_path:'render.json',ppq:96,zero_tick:0}
    const handoff = await good('handoff',place,{save_as:'handoff.json'})
    assert.equal(handoff.status,'assets_verified')
    assert.equal(handoff.dry.asset.sha256,render.audio.sha256)
    const badReceipt = await json(path.join(root,'render.json'))
    badReceipt.result.audio.path = runtimeFile
    await write(path.join(root,'bad-receipt.json'),badReceipt)
    await denied('receiptAudio','handoff',{...place,receipt_path:'bad-receipt.json'})
    await good('export',{...pinned,format:'gen3',output_path:'copy.json'})
    const port = await good('import',{project_path:'portable.flow.sqlite',source_path:'copy.json'})
    assert.equal(port.revision_sha256,pinned.revision_sha256)
    const legacyMigrations = []
    for (const [v,file] of [[1,legacy.score],[2,legacy.v2]]) {
      const source_path = 'v'+v+'.json'
      await copyFile(file.path,path.join(workspace,source_path))
      const imported = await good('import',{project_path:'v'+v+'.flow.sqlite',source_path:path.join(workspace,source_path)})
      assert.equal(file.sha256,await digest(file.path))
      legacyMigrations.push({source:file,revision:imported.revision_sha256})
    }
    const badSource = await json(path.join(root,'copy.json'))
    badSource.song.clock.beat.path = runtimeFile
    await write(path.join(root,'bad-import.json'),badSource)
    await denied('sourceAudio','import',{project_path:'bad.flow.sqlite',source_path:'bad-import.json'})
    await expectAbsent(path.join(root,'bad.flow.sqlite'))
    const proposals = await good('propose',{revision_sha256,mode,options:{word_ids:['line:w1'],source:'supplied',texts:['blue','true'],use_model_for_ranking:false,rebind_equal_syllables:true}})
    assert.equal(proposals.candidates.length,2)
    const choices = proposals.candidates.map(({status,revision_sha256})=>({status,revision_sha256}))
    assert.ok(choices.some(c=>c.status==='eligible'),JSON.stringify(choices))
    const analysis = await good('analyze',{revision_sha256,audio_path:beat,analysis_path:'analysis.json',take_id:'test'})
    const selection = analysis.candidates.find(row=>row.project_offset_sample>row.project_peak_sample)
    assert.ok(selection,JSON.stringify(analysis).slice(0,1200))
    const adoption = {revision_sha256,analysis_path:'analysis.json',analysis_sha256:analysis.analysis_sha256,event_ids:[selection.id]}
    const badTake = await json(path.join(root,'analysis.json'))
    badTake.observation.audio.path = runtimeFile
    await write(path.join(root,'bad-analysis.json'),badTake)
    await denied('adoptAudio','adopt',{...adoption,analysis_path:'bad-analysis.json'})
    const adopted = await good('adopt',adoption)
    assert.equal(adopted.evidence.verified_event_links,1)
    const history = await good('history',{})
    const restricted = await api('select',{preset:'flow-check-restricted'})
    assert.ok(!restricted.tools.includes('flow_score'))
    const deniedTool = await api('call',{name:'flow_score',arguments:{operation:'capabilities'}})
    assert.equal(deniedTool.output.isError,true)
    const restored = await api('select',{preset})
    checkProduction(restored,true)
    assert.equal((await call('workspace_files',{action:'status'},id)).task_root,root)
    await write(path.join(receipts,'gen3.json'),{...evidence,sessionId:id,core:cap.result.version,scope:{general,other,production,restricted,restored},legacy:{reopened,oldHandoff,oldV2:oldV2.ok,rankEqual:true},guards,checks,compact,timeline,history,legacyMigrations,choices,adopted,analysis:{hash:analysis.analysis_sha256,count:analysis.candidate_count,selection},compare,assessment,portable:port.revision_sha256,render:render.audio,handoff,project:await artifactReceipt(project),root,noModelRequests:true})
    console.log('DSH Gen3 isolated upgrade passed',id,checks,Object.keys(guards))
  } else {
    const previous = await json(path.join(receipts,'gen3.json'))
    const reopened = await api('reopen',{sessionId:previous.sessionId})
    checkProduction(reopened,true)
    assert.equal(await digest(previous.project.path),previous.project.sha256)
    const history = await flow({operation:'gen3-history',request:{project_path:previous.project.path}},previous.sessionId)
    assert.equal(history.ok,true)
    assert.deepEqual(history.result,previous.history)
    await write(path.join(receipts,'reopen.json'),{...evidence,reopened,history:history.result})
    console.log('Cold reopen passed',reopened.sessionId)
  }

} catch (error) {
  console.error(redact(error.stack ?? String(error)))
  process.exitCode = 1
} finally {
  if (origin && cookie) await api('exit').catch(() => { if (!closed) child.kill() })
  else if (!closed) child.kill()
  if (!await Promise.race([exited.then(() => true), delay(10000, false, {ref: false})]) && !closed) child.kill()
  await exited
  await writeFile(path.join(receipts, phase + '-host.log'), redact(logs))
}
