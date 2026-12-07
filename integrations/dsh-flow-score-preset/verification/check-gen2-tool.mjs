import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import * as fs from 'node:fs/promises'
import path from 'node:path'
import {registerFlowTools} from '../flow.js'

const scratch = process.argv[2]
assert(scratch && path.isAbsolute(scratch), 'Pass the absolute path to an existing scratch directory')
const parent = await fs.realpath(scratch)
const root = await fs.mkdtemp(path.join(parent, 'gen2-adapter-'))
const grant = {sessionId: 'verification', root, workspace: root}
const fixtures = []
let bytes = 0
const calls = []
let readOnly = false

async function save(name, value) {
  const file = path.join(root, name)
  const payload = JSON.stringify(value)
  await fs.writeFile(file, payload, {flag: 'wx'})
  fixtures.push(file)
  bytes += Buffer.byteLength(payload)
  return createHash('sha256').update(payload).digest('hex')
}

function register(includeHandoff) {
  const tools = new Map()
  registerFlowTools({
    resolveRuntime: async () => ({flowExecutable: process.execPath}),
    tool: def => tools.set(def.name, def),
    grant: async () => grant,
    serial: (_sessionId, action) => action(),
    addressed: async (_grant, name) => {
      const file = path.resolve(root, name)
      const relative = path.relative(root, file)
      if (relative === '..' || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
        throw Error('outside task grant')
      }
      return relative === 'alias.wav' ? path.join(root, 'beat.wav') : file
    },
    exists: file => fs.lstat(file).catch(error => {
      if (error.code === 'ENOENT') return null
      throw error
    }),
    mode: () => readOnly ? 'read-only' : 'workspace-write',
    taskRoot: async () => { if (readOnly) throw Error('read-only') },
    runProcess: async (argv, options, _signal, invocation) => {
      calls.push({argv, env: options.env, ...invocation, input: JSON.parse(invocation.input)})
      return {exit_code: 0, stdout: '{"ok":true}'}
    },
    includeHandoff,
  })
  return tools
}

const tools = register(false)
const tool = tools.get('flow_score')
const run = async args => {
  await tool.execute(args, {})
  return calls.at(-1)
}
async function reject(args, error) {
  const previousCalls = calls.length
  await assert.rejects(() => tool.execute(args, {}), error)
  assert.equal(calls.length, previousCalls, 'An unauthorized request must stop before the child process')
}

try {
  assert.deepEqual([...tools.keys()], ['flow_score'])
  assert.deepEqual([...register(true).keys()], ['flow_score', 'flow_handoff'])
  const allowed = tool.parameters.properties.operation.enum
  for (const name of ['new', 'analyze', 'adopt', 'revise', 'plan', 'render', 'handoff']) {
    assert(allowed.includes('gen2-' + name))
  }
  await reject({operation: 'model-download'}, /enabled Flow Score operation/)

  const outside = path.join(parent, 'outside.wav')
  const beat = path.join(root, 'beat.wav')
  const document = {schema_version: '2.0', id: 'song', clock: {beat: {path: beat}}}
  const plan = {schema_version: '2.0', revision_sha256: 'r', clock: document.clock}
  await save('document.json', {ok: true, result: {document, document_sha256: 'd'}})
  await save('legacy.json', {ok: true, result: {candidates: [{eligible: true, score: {id: 'legacy'}}]}})
  await save('revisions.json', {ok: true, result: {candidates: [
    {status: 'rejected'}, {status: 'eligible', document, document_sha256: 'candidate-hash'},
  ]}})
  await save('plan.json', {ok: true, result: {plan, plan_sha256: 'p', revision_sha256: 'r'}})
  const receipt = {audio: {path: path.join(root, 'vocal.wav')}, plan_sha256: 'p', revision_sha256: 'r'}
  await save('render.json', {ok: true, result: receipt})
  const analysisHash = await save('take.json', {observation: {audio: {path: beat}}})
  const outsideHash = await save('outside-take.json', {observation: {audio: {path: outside}}})

  const analyze = {operation: 'gen2-analyze', score_file: 'document.json',
    request: {audio_path: 'beat.wav', analysis_path: 'new-take.json'}}
  readOnly = true
  await reject(analyze, /read-only/)
  readOnly = false
  const analyzed = await run(analyze)
  assert.deepEqual(analyzed.input, {document, audio_path: beat, analysis_path: path.join(root, 'new-take.json')})
  assert.equal(analyzed.env.HF_HUB_OFFLINE, '1')
  await reject({...analyze, save_as: 'new-take.json'}, /separate new paths/)
  await reject({...analyze, request: {...analyze.request, analysis_path: 'take.json'}}, /already exists/)
  await reject({...analyze, request: {...analyze.request, analysis_path: '../outside.json'}}, /outside task grant/)

  const adopt = {operation: 'gen2-adopt', score_file: 'document.json',
    request: {analysis_path: 'take.json', analysis_sha256: analysisHash}}
  assert.deepEqual((await run(adopt)).input, {document, base_sha256: 'd',
    analysis_path: path.join(root, 'take.json'), analysis_sha256: analysisHash})
  await reject({...adopt, request: {...adopt.request, analysis_sha256: outsideHash}}, /does not match analysis_sha256/)
  await reject({...adopt, request: {analysis_path: 'outside-take.json', analysis_sha256: outsideHash}}, /outside task grant/)

  const revise = {operation: 'gen2-revise', score_file: 'revisions.json', candidate: 1}
  assert.equal((await run(revise)).input.base_sha256, 'candidate-hash')
  assert.equal((await run({...revise, request: {base_sha256: 'caller-pin'}})).input.base_sha256, 'caller-pin')
  await reject({...revise, candidate: 0}, /eligible Gen 2 revision/)
  await reject({...revise, request: {alternatives: [{edits: [
    {op: 'set_clock', value: {beat: {path: outside}}},
  ]}]}}, /outside task grant/)

  const render = {operation: 'gen2-render', score_file: 'plan.json',
    request: {backend: 'soulx-singer', output_path: 'vocal.wav'}}
  const rendered = await run(render)
  assert.deepEqual(rendered.input, {plan, plan_sha256: 'p', backend: 'soulx-singer', output_path: receipt.audio.path})
  assert.equal(rendered.killTree, true)
  await reject({...render, score_file: undefined,
    request: {plan: {...plan, clock: {beat: {path: path.join(root, 'alias.wav')}}}}}, /canonical protected path/)
  await reject({...render, score_file: undefined,
    request: {plan: {...plan, clock: {beat: {path: outside}}}}}, /outside task grant/)

  const handoff = {operation: 'gen2-handoff', score_file: 'plan.json', receipt_file: 'render.json', request: {ppq: 96}}
  assert.deepEqual((await run(handoff)).input,
    {ppq: 96, plan, plan_sha256: 'p', revision_sha256: 'r', render_receipt: receipt})
  await reject({...handoff, receipt_file: undefined, request: {render_receipt: {audio: {path: outside}}}}, /outside task grant/)
  assert.deepEqual((await run({operation: 'validate', score_file: 'legacy.json', candidate: 0})).input,
    {score: {id: 'legacy'}})
} finally {
  for (const file of fixtures) await fs.unlink(file)
  await fs.rmdir(path.join(root, '.runtime')).catch(error => { if (error.code !== 'ENOENT') throw error })
  await fs.rmdir(root)
}

console.log(`Gen 2 adapter policy and saved-request checks passed. Reclaimed ${bytes} fixture bytes.`)
