import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {createHash, randomBytes} from 'node:crypto'
import {readFile, realpath, writeFile, stat} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
import {setTimeout as delay} from 'node:timers/promises'

const lab = path.resolve(process.argv[2])
const requestPath = path.resolve(process.argv[3])
const mode = process.argv[4] ?? 'singing'
assert.ok(['singing', 'basalt', 'qwen4'].includes(mode))
const work = path.join(lab, 'work')
const delivery = path.join(lab, 'delivery')
const workspace = path.join(delivery, 'dsh-workspace')
const evidence = path.join(delivery, 'receipts')
const desktop = path.join(process.env.LOCALAPPDATA, 'Programs', 'DeepSeek Harness')
const preset = 'flow-score-production'
const home = path.join(work, 'dsh-home')
const profile = mode === 'singing' ? 'singing-check' : 'basalt-check'
const pkg = await realpath(path.join(home, 'profiles', profile, 'node_modules', 'dsh-flow-score-preset'))
const json = async input => JSON.parse(await readFile(input,'utf8'))
const save = (name,value) => writeFile(path.join(evidence,name),JSON.stringify(value,null,2)+'\n')
const sha = async input => createHash('sha256').update(await readFile(input)).digest('hex')
const bundle = await json(path.join(pkg,'package.json'))
assert.equal(bundle.version, (await json(new URL('../package.json', import.meta.url))).version)
const packed = {version:bundle.version,installed:pkg,sha256:await sha(
  path.join(delivery,'packages',`dsh-flow-score-preset-${bundle.version}.tgz`))}
const secret = randomBytes(32).toString('hex')
const probe = fileURLToPath(new URL('./host-probe.mjs', import.meta.url)).replaceAll('\\', '/')
const patch = path.join(work,'dsh-verify-patch.json')
await writeFile(patch,JSON.stringify([
  ...['session-title-llm','llm-deepseek','llm-deepseek-account','llm-pi-ai','tool-executor-ptc']
    .map(id=>({id,disabled:true})),
  {id:'agent-default-model',config:{provider:'flow-verification',model:'tool-call-only'}},
  {insert:[{id:'flow-score-verification',name:probe}]},
]))
const selectedEnv = ['PATH','Path','PATHEXT','SystemRoot','WINDIR','USERPROFILE','LOCALAPPDATA',
  'APPDATA','ProgramFiles','ProgramW6432','ProgramFiles(x86)','ProgramData','ComSpec']
const env = Object.fromEntries(selectedEnv.filter(key=>process.env[key]!==undefined).map(key=>[key,process.env[key]]))
Object.assign(env, {ELECTRON_RUN_AS_NODE:'1', DSH_HOME:home, DSH_AGENTS_HOME:path.join(work,'dsh-agents'),
  DSH_TELEMETRY_DISABLED:'1', TEMP:path.join(work,'tmp'), TMP:path.join(work,'tmp'),
  FLOW_SCORE_EXECUTABLE:path.join(work,'core-venv','Scripts','flow-score.exe'),
  FLOW_SCORE_SOULX_CONFIG:path.join(work,'soulx.json'),
  FLOW_SCORE_BASALT_CONFIG:path.join(work,'basalt.json'),
  FLOW_VERIFY_WORKSPACE:workspace, FLOW_VERIFY_SECRET:secret, NO_PROXY:'127.0.0.1,localhost'})
const bin = path.join(desktop,'resources','app.asar','dsh','node_modules','@deepseek-ai','dsh-desktop-host','lib','cli.js')
const child = spawn(path.join(desktop,'DeepSeek Harness.exe'),['--expose-internals',bin,'--profile',profile,
  '--patch',patch,'--no-open','--host','127.0.0.1','--port','0'],
  {env,cwd:workspace,windowsHide:true,stdio:['ignore','pipe','pipe']})
let logs='', closed=false
for(const s of [child.stdout,child.stderr]) s.setEncoding('utf8').on('data',value=>{logs+=value})
const exited = new Promise((resolve,reject)=>{
  child.once('error',reject)
  child.once('close',code=>{closed=true;resolve(code)})
})
let origin,cookie,sessionId
const redact = value => value.replace(/([?&#](?:token|key)=)[^\s"'<>]+/giu,'$1[REDACTED]').replaceAll(secret,'[REDACTED]')
async function api(action,payload={}){
  const response=await fetch(origin+'/api/flow-score-verification',{method:'POST',
    headers:{origin,cookie,'x-verification':secret,'content-type':'application/json'},
    body:JSON.stringify({action,...payload}),signal:AbortSignal.timeout(307000)})
  const text=await response.text()
  assert.ok(response.ok,redact(text).slice(0,2800))
  return JSON.parse(text).result
}
async function tool(name,args){
  const reply=await api('call',{name,arguments:args})
  assert.equal(reply.sessionId,sessionId)
  assert.ok(!reply.result.isError,JSON.stringify(reply.result).slice(0,3200))
  return reply.result.value
}
try{
  let url
  for(let i=0;i<300&&!closed;i++){
    url=/http:\/\/127\.0\.0\.1:\d+\/\?token=[^\s]+/.exec(logs)?.[0]
    if(url)break
    await delay(150)
  }
  assert.ok(url,redact(logs).slice(-2500))
  origin=new URL(url).origin
  const login=await fetch(url,{redirect:'manual',signal:AbortSignal.timeout(15000)})
  cookie=login.headers.getSetCookie().map(item=>item.split(';',1)[0]).join('; ')
  assert.ok(cookie)
  assert.ok((await api('ready')).services)
  const created=await api('create')
  sessionId=created.sessionId
  assert.equal(created.defaultFlowTool,false)
  const selected=await api('select')
  assert.equal(selected.declaredPreset,preset)
  assert.equal(selected.inheritedFlowTool,false)
  assert.deepEqual(new Set(selected.tools),new Set(['workspace_files','flstudio','flow_score','flow_handoff','skill']))
  const skill=await tool('skill',{name:'flow-score-production'})
  assert.ok(skill)
  const capability=await tool('flow_score',{operation:'capabilities'})
  assert.equal(capability.result.version,'0.1.5')
  if (mode === 'singing') await checkSinging(selected, skill, capability.result)
  else await checkBasalt(selected, skill, capability.result)
  console.log('Verified DSH',bundle.version,mode,'in isolated session',sessionId)
} catch(error){
  console.error(redact(error.stack??String(error)))
  process.exitCode=1
} finally {
  if (origin&&cookie) await api('exit').catch(()=>{if(!closed)child.kill()})
  else if(!closed) child.kill()
  if(!await Promise.race([exited.then(()=>true),delay(12000,false,{ref:false})])&&!closed) child.kill()
  await exited.catch(()=>{})
  await writeFile(path.join(evidence,mode === 'singing' ? 'dsh-host.log' : `dsh-${mode}-host.log`),redact(logs))
}

async function checkBasalt(selected, skill, capability) {
  const qwen = mode === 'qwen4'
  const backends = qwen ? ['basalt-qwen4-35b-a3b-nvfp4'] : ['basalt-gemma4-12b', 'basalt-gemma4-26b']
  assert.equal(capability.basalt_scoring.status,'configured')
  assert.ok(qwen ? capability.basalt_scoring.qwen4.engine_exists : capability.basalt_scoring.engine_exists)
  const skillText=await readFile(path.join(pkg,'skills','flow-score-production','SKILL.md'),'utf8')
  for (const backend of backends) {
    assert.ok(skillText.includes(backend) && capability.basalt_scoring.model_files_exist[backend])
  }
  const schema=await tool('flow_score',{operation:'schema',request:{command:'rank-candidates'}})
  assert.equal(schema.result.request.properties.scoring_backend.default,'mumble-rhyme')
  assert.equal((await api('permission',{preset:'read-only'})).sandbox,'read-only')
  const sample=await json(requestPath)
  delete sample.scoring_backend
  const request=qwen ? sample : {...sample, right:' to read.'}
  const rank=(opts, extra={}) => tool('flow_score',{operation:'rank-candidates',request:{...request,...opts},...extra})
  const baseline=await rank({use_model:false})
  assert.equal(baseline.result.scoring_mode,'phonetic_only')
  const rhymeWeights=response=>Object.fromEntries(response.candidates.map(row=>[row.text,[row.rhyme,row.syllable_weight]]))
  const denied=await rank({use_model:false},{save_as:'denied-rank.json'})
  assert.equal(denied.status,'rejected')
  const results={}
  for (const backend of backends) {
    const rated=await rank({scoring_backend:backend})
    assert.ok(rated.ok,JSON.stringify(rated))
    const value=rated.result
    assert.equal(value.scoring_backend,backend)
    assert.equal(value.scoring_mode,'supplied_scores')
    assert.deepEqual(rhymeWeights(value),rhymeWeights(baseline.result))
    if (qwen) {
      assert.equal(value.basalt.runtime.context_tokens,256)
      assert.equal(value.basalt.runtime.prompt_cache_slots,0)
      assert.ok(value.basalt.input_scores.every(row=>row.prefix_tokens_reused===0 &&
        row.candidate.tokens>0 && row.right.tokens>0 &&
        row.tokens.every(token=>![248068,248069].includes(token.token_id) && Number.isFinite(token.logp))))
    } else {
      assert.deepEqual(value.candidates.map(row=>row.text),['light','flight','door'])
      assert.deepEqual(value.basalt.input_scores.map(row=>row.tokens[0].token_id),[10224,2214,5232])
      assert.ok(value.basalt.input_scores.every(row=>row.candidate.tokens===1 && row.right.tokens===3))
    }
    results[backend]=value
  }
  await save(`dsh-${mode}.json`,{status:'verified',sessionId,activePreset:selected.declaredPreset,tools:selected.tools,
    package:packed,capability:capability.basalt_scoring,skill:{name:skill.name,provider:skill.provider},
    scoringDefault:schema.result.request.properties.scoring_backend.default,
    deniedWrite:denied,input:request,baseline:baseline.result,results,agentModelRequests:0})
}

async function checkSinging(selected, skill, capability) {
  assert.match(await readFile(path.join(pkg,'skills','flow-score-production','SKILL.md'),'utf8'),/singing-render/)
  assert.equal(capability.singing.status,'paths_configured')
  assert.ok(capability.operations.includes('singing-plan'))
  const template=(await json(requestPath)).singing_score
  const sample={operation:'singing-render',request:{singing_score:template,output_path:'denied.wav'}}
  assert.equal((await api('permission',{preset:'read-only'})).sandbox,'read-only')
  const denied=await tool('flow_score',sample)
  assert.equal(denied.status,'rejected')
  assert.equal((await api('permission',{preset:'workspace-write'})).sandbox,'workspace-write')
  const grant=await tool('workspace_files',{action:'status'})
  assert.equal(grant.session_id,sessionId)
  assert.equal(await stat(path.join(grant.task_root,'denied.wav')).catch(e=>e.code),'ENOENT')
  const outside=path.join(workspace,'escape.wav')
  const escaped=await tool('flow_score',{...sample,request:{...sample.request,output_path:outside}})
  assert.equal(escaped.status,'rejected')
  assert.equal(await stat(outside).catch(e=>e.code),'ENOENT')

  const sec=60/(template.clock.bpm*template.ppq)
  const source={id:'singing-test',clock:template.clock,
    lyrics:template.notes.map(n=>({id:'text-'+n.id,text:n.lyric})),
    melody:template.notes.map(n=>({id:n.id,start_sec:n.start_tick*sec,duration_sec:n.length_tick*sec,
      pitch:[{offset_sec:0,hz:440*2**((n.midi_pitch-69)/12)}]})),
    flow:template.notes.map((n,i)=>({id:'slot-'+n.id,start_sec:i*.5+.02,duration_sec:.05})),
    alignments:template.notes.map(n=>({slot_id:'slot-'+n.id,lyric:{line_id:'text-'+n.id,syllable_index:0},melody_ids:[n.id]}))}
  const plan=await tool('flow_score',{operation:'singing-plan',request:{score:source},save_as:'plan.json'})
  assert.ok(plan.ok,JSON.stringify(plan))
  assert.deepEqual(plan.result.singing_score.notes.map(n=>n.start_tick),[0,384+96,2*480])
  const call={operation:'singing-render',score_file:'plan.json',request:{output_path:'singing.wav'},save_as:'render.json'}
  const voice=await tool('flow_score',call)
  assert.ok(voice.ok,JSON.stringify(voice).slice(0,3500))
  assert.equal(voice.result.backend,'soulx-singer')
  assert.equal(voice.result.execution.mode,'score')
  assert.equal(voice.result.audio.frames,66150)
  assert.equal(await sha(voice.result.audio.path),voice.result.audio.sha256)
  const handoff=await tool('flow_handoff',{score_file:'plan.json',ppq:96,score_zero_tick:96,preview_receipt:'render.json'})
  assert.equal(handoff.status,'verified')
  assert.equal(handoff.sample_zero_tick,96)
  assert.equal(handoff.ticks_per_bar,288)
  assert.equal(handoff.length_tick,288)
  const duplicate=await tool('flow_score',{...call,save_as:'duplicate-response.json'})
  assert.equal(duplicate.status,'rejected')
  assert.equal(await sha(voice.result.audio.path),voice.result.audio.sha256)
  await save('dsh.json',{status:'verified',sessionId,activePreset:selected.declaredPreset,tools:selected.tools,
    package:packed,
    capability:capability.singing,skill:{name:skill.name,provider:skill.provider,resourceBase:skill.resourceBase},
    guard:{readOnly:denied,outside:escaped,overwrite:duplicate},
    compiled:plan.saved_as,voice:voice.result,handoff,modelRequests:0})
}
