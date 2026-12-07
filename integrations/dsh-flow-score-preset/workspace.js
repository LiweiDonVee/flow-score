/** Host-owned, recoverable task files and a fixed protected FL CLI entry. */
import * as fs from 'node:fs/promises'
import {constants} from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import {createHash,randomUUID} from 'node:crypto'
import {spawn} from 'node:child_process'
import {registerFlowTools} from './flow.js'
export const name='flow-score-production-workspace'
export const inject=['tools','sandboxPolicy','approval']
const digest=value=>createHash('sha256').update(value).digest('hex')
const within=(file,root)=>file===root||file.startsWith(root+path.sep)
const norm=value=>path.resolve(value).toLowerCase()
const exists=async file=>{try{return await fs.lstat(file)}catch(e){if(e.code==='ENOENT')return null;throw e}}
const home=()=>process.env.DSH_HOME??path.join(os.homedir(),'.dsh')
const key=value=>digest(value).slice(0,24)
const states=new Map(),queues=new Map()
const fail=(reason,error)=>({status:'rejected',reason_code:reason,error:String(error?.message??error),
 next_action:'Use workspace_files status for the task root and supported operations. Original sources remain read-only.'})
const text=value=>[{type:'text',text:JSON.stringify(value)}]
const sourceTypes=new Set(['.flp','.fst','.fsc','.wav','.mp3','.flac','.ogg','.aif','.aiff','.mp4','.mov','.mid','.midi','.json','.md','.txt'])
const textTypes=new Set(['.json','.md','.txt','.csv','.tsv'])
function spelling(value){
 if(typeof value!=='string'||!value||value.includes('\0')||/^[a-z]:[^\\/]/i.test(value)
   ||value.startsWith('\\\\')||value.startsWith('//')||value.slice(2).includes(':')
   ||value.split(/[\\/]/).some(p=>p.endsWith(' ')||p.endsWith('.')))
  throw Error('Device, UNC, drive-relative, ADS or ambiguous paths are not admitted')
 return value
}
async function canonical(value){
 const full=path.resolve(spelling(value))
 let parent=full,tail=[]
 while(!(await exists(parent))){const next=path.dirname(parent);if(next===parent)throw Error('No existing path ancestor');tail.unshift(path.basename(parent));parent=next}
 return path.resolve(await fs.realpath(parent),...tail)
}
async function serial(id,action){
 const previous=queues.get(id)??Promise.resolve()
 const current=previous.catch(()=>{}).then(action);queues.set(id,current)
 try{return await current}finally{if(queues.get(id)===current)queues.delete(id)}
}
async function writeNew(file,value){await fs.writeFile(file,JSON.stringify(value,null,2)+'\n',{flag:'wx'})}

function localRuntimePath(value,field){
 if(typeof value!=='string'||!path.isAbsolute(value)||(process.platform==='win32'&&!/^[a-z]:[\\/]/i.test(value)))
  throw Error(`Flow Score runtime.json needs an absolute local ${field}`)
 return spelling(value)
}

async function flowRuntime(config,storage){
 let local
 if(config.flowExecutable==null||config.mumbleExecutable==null){
  const file=path.join(storage,'runtime.json')
  const contents=await fs.readFile(file,'utf8').catch(error=>{if(error.code!=='ENOENT')throw error})
  if(contents!==undefined){
   try{local=JSON.parse(contents.replace(/^\uFEFF/,''))}catch{throw Error(`Invalid JSON in Flow Score runtime file: ${file}`)}
   if(!local||typeof local!=='object'||Array.isArray(local))throw Error(`Expected a JSON object in Flow Score runtime file: ${file}`)
  }
 }
 return {
  flowExecutable:config.flowExecutable??(local?localRuntimePath(local.flowExecutable,'flowExecutable'):process.env.FLOW_SCORE_EXECUTABLE),
  mumbleExecutable:config.mumbleExecutable??(local?.mumbleExecutable===undefined
   ?process.env.FLOW_SCORE_MUMBLE_EXECUTABLE:localRuntimePath(local.mumbleExecutable,'mumbleExecutable')),
 }
}

export function apply(ctx,config={}){installWorkspace(ctx,config)}

export function installWorkspace(ctx,config,{shared=false}={}){
 const storage=path.resolve(config.storageRoot??path.join(home(),'flow-score-production'))
 const role=config.role??'parent'
 const defaultCli=path.join(os.homedir(),'AppData/Roaming/uv/tools/flstudio-cli')
 const python=path.resolve(config.python??path.join(defaultCli,'Scripts','python.exe'))
 const token=`${storage}:${role}:${shared?'shared':'scoped'}`
 const active=new Set()
 let canonicalControls

 async function controlsContain(file){
  if(!shared)return false
  canonicalControls??=Promise.all([storage,home(),path.join(os.homedir(),'.dsh'),path.join(os.homedir(),'.codex'),
   path.join(os.homedir(),'.flow-score'),defaultCli].map(canonical))
  const folded=norm(file)
  return (await canonicalControls).some(root=>within(folded,norm(root)))
 }

 async function grant(agent){
  if(!agent?.session)throw Error('An actual Agent Session is required')
  const id=agent.session.id,cacheKey=`${token}:${id}`
  if(states.has(cacheKey))return states.get(cacheKey)
  const header=agent.session.header,workspace=await canonical(header.cwd)
  if(await controlsContain(workspace))throw Error('Select a project workspace outside the Host and CLI configuration directories')
  const owner=key(id),control=path.join(storage,'sessions',owner),file=path.join(control,'grant.json')
  await fs.mkdir(control,{recursive:true})
  let value
  if(await exists(file))value=JSON.parse(await fs.readFile(file,'utf8'))
  else{
   const parentId=header.parentSession
   let parent
   if(parentId){
    const parentFile=path.join(storage,'sessions',key(parentId),'grant.json')
    if(!(await exists(parentFile)))throw Error('Parent has no protected workspace grant; child cannot create a broader scope')
    parent=JSON.parse(await fs.readFile(parentFile,'utf8'))
   }else if(role!=='parent')throw Error('This sound designer requires a protected parent Session')
   const root=parent?path.join(parent.root,'agents',owner):path.join(workspace,'.fl-autonomy',owner)
   const configuredRoots=await Promise.all((config.libraryReadRoots??[]).map(canonical))
   const libraryReadRoots=parent?(config.libraryReadRoots===undefined?(parent.libraryReadRoots??[]):configuredRoots):configuredRoots
   if(parent&&libraryReadRoots.some(root=>!(parent.libraryReadRoots??[]).some(allowed=>within(norm(root),norm(allowed)))))throw Error('Child library roots exceed its parent read grant')
   const libraryCatalog=parent?(parent.libraryCatalog??null):config.libraryCatalog?await canonical(config.libraryCatalog):null
   if(parent&&config.libraryCatalog&&await canonical(config.libraryCatalog)!==libraryCatalog)throw Error('Child cannot replace its parent library catalog')
   value={schema_version:1,sessionId:id,parentSessionId:parentId??null,rootOwnerSessionId:parent?.rootOwnerSessionId??id,
    root,workspace,parentRoot:parent?.root??null,role,control,vault:path.join(control,'history')}
   Object.assign(value,{libraryReadRoots,libraryCatalog})
   try{await writeNew(file,value)}catch(e){if(e.code!=='EEXIST')throw e;value=JSON.parse(await fs.readFile(file,'utf8'))}
  }
  if(value.sessionId!==id||value.workspace!==workspace||value.role!==role
    ||!within(norm(value.root),norm(workspace))||!within(norm(value.control),norm(storage)))
   throw Error('Stored grant identity does not match this Session; no fallback to broader permissions')
  // A configured parent may acquire this newly authorized read capability on
  // recomposition; write boundaries and the original grant identity stay intact.
  if(!shared&&role==='parent'&&config.libraryCatalog&&!value.libraryCatalog){
   value.libraryCatalog=await canonical(config.libraryCatalog)
   value.libraryReadRoots=await Promise.all((config.libraryReadRoots??[]).map(canonical))
   await fs.writeFile(file,JSON.stringify(value,null,2)+'\n')
  }
  states.set(cacheKey,value);return value
 }
 function mode(agent){return ctx.sandboxPolicy.resolve({session:agent.session}).mode}
 function writable(agent){if(mode(agent)==='read-only')throw Error('fl_workspace_read_only: user selected read-only; choose workspace-write for task edits')}
 async function taskRoot(g,agent){
  writable(agent)
  if(norm(await canonical(g.root))!==norm(g.root))throw Error('Task root alias changed; no directory was created')
  await fs.mkdir(g.root,{recursive:true});await fs.mkdir(g.vault,{recursive:true})
 }
 async function addressed(g,value,write=false){
  const lexical=path.isAbsolute(spelling(value))?path.resolve(value):path.resolve(g.root,value)
  const file=await canonical(lexical)
  const folded=norm(file)
  if(await controlsContain(file)||shared&&g.libraryCatalog&&folded===norm(g.libraryCatalog))
   throw Error('Host, CLI and library configuration files are outside the Flow Score project scope')
  if(write){
   if(!within(folded,norm(g.root))||folded===norm(g.root)||within(folded,norm(path.join(g.root,'inputs')))
      ||within(folded,norm(path.join(g.root,'agents'))))throw Error('fl_workspace_boundary: only this task output tree is writable')
   for(let part=lexical;within(norm(part),norm(g.root));part=path.dirname(part)){
    const info=await exists(part);if(info?.isSymbolicLink())throw Error('Writes through junctions/symlinks are blocked')
    if(norm(part)===norm(g.root))break
   }
   const info=await exists(file)
   if(info?.isFile()&&info.nlink>1)throw Error('A multi-link artifact must be imported as an independent copy')
  }else{
   const readable=[g.root,g.workspace,...(g.parentRoot?[g.parentRoot]:[])]
   if(!shared)readable.push(...(g.libraryReadRoots??[]),path.join(os.homedir(),'.codex/skills'),path.join(os.homedir(),'.dsh/skills'),
    ...['ProgramFiles','ProgramW6432','ProgramFiles(x86)'].filter(k=>process.env[k]).map(k=>path.join(process.env[k],'Image-Line')))
   if(!readable.some(root=>within(folded,norm(root)))||within(folded,norm(storage)))
    throw Error(shared?'Read is outside this Flow Score task/project':'Read is outside this task/project and approved FL/Skill roots')
   const managed=path.relative(g.workspace,file).split(path.sep).some(part=>part.toLowerCase()==='.fl-autonomy')
   if(managed&&!within(folded,norm(g.root))){
    const parentInput=g.parentRoot&&within(folded,norm(g.parentRoot))
      &&!within(folded,norm(path.join(g.parentRoot,'agents')))
    if(!parentInput)throw Error('Other Sessions and sibling agent workspaces are not readable task inputs')
   }
  }
  return file
 }
 async function snapshot(g,file,action){
  const info=await exists(file);if(!info)return null
  if(!info.isFile())throw Error('Recovery currently addresses individual files, not recursive directory mutations')
  const id=randomUUID(),blob=path.join(g.vault,id+'.blob')
  await fs.mkdir(g.vault,{recursive:true});await fs.copyFile(file,blob,constants.COPYFILE_EXCL)
  const record={id,path:file,sha256:digest(await fs.readFile(blob)),action,blob}
  await writeNew(path.join(g.vault,id+'.json'),record);return record
 }
 async function status(g,agent){return {status:'verified',mode:mode(agent),task_root:g.root,session_id:g.sessionId,
  parent_session:g.parentSessionId,source_policy:'Read/import originals; create independent task copies. Inputs and other agents are read-only.',
  write_policy:'Only task outputs; existing files are versioned; trash is recoverable; export outside task requires user approval.',
  process_policy:'Fixed protected CLI operations only; no arbitrary shell, live API, installation or unrestricted GUI.',
  library:{catalog:g.libraryCatalog??null,read_only_roots:g.libraryReadRoots??[],
   usage:'flstudio library search/inspect/audition use the fixed catalog; workspace_files import accepts asset_id. Catalog rebuild and source writes are unavailable.'},
  boundary:'Tool-request protection. Trusted FL/plugins and the DSH Host are not OS-isolated.'}}

 async function publishExternal(g,bytes,destination,exec,action){
  if(role!=='parent')throw Error('Only the protected parent can request an external file operation')
  const outside=await canonical(destination)
  const controls=[storage,path.join(os.homedir(),'.dsh'),path.join(os.homedir(),'.codex'),path.dirname(path.dirname(python)),
   ...['WINDIR','ProgramFiles','ProgramW6432','APPDATA','LOCALAPPDATA'].filter(k=>process.env[k]).map(k=>process.env[k])]
  if(controls.some(root=>within(norm(outside),norm(root)))||!sourceTypes.has(path.extname(outside).toLowerCase()))throw Error('Export/restore cannot target executable, system, Host or CLI control files')
  const before=await exists(outside),oldHash=before?.isFile()?digest(await fs.readFile(outside)):null
  if(before&&!before.isFile())throw Error('External target is not a regular file')
  const outcome=await ctx.approval.request({agent:exec.agent,toolName:'workspace_files',callId:exec.callId,
   reason:action,displayReason:{en:`${action}: ${outside}. Existing SHA256: ${oldHash??'new file'}. New SHA256: ${digest(bytes)}. A recoverable copy is retained before overwrite.`,
   zh:`${action}：${outside}。现有 SHA256：${oldHash??'新文件'}；新 SHA256：${digest(bytes)}。覆盖前保留恢复副本。`},signal:exec.signal})
  if(outcome!=='allowed-once')return {status:'rejected',reason_code:'external_file_not_approved',destination:outside,files_changed:false}
  exec.signal?.throwIfAborted();writable(exec.agent)
  if(norm(await canonical(destination))!==norm(outside))throw Error('Target identity changed after approval')
  const now=await exists(outside)
  if(Boolean(now)!==Boolean(before)||now&&digest(await fs.readFile(outside))!==oldHash)throw Error('Target changed after approval; no operation was applied')
  const prior=await snapshot(g,outside,'external-export-before-overwrite')
  const temporary=outside+'.'+randomUUID()+'.tmp';await fs.writeFile(temporary,bytes,{flag:'wx'});await fs.rename(temporary,outside)
  return {status:'artifact_ready',output:outside,sha256:digest(bytes),previous_version:prior?.id??null}
 }

 async function files(args,exec){
  const g=await grant(exec.agent)
  return serial(g.sessionId,async()=>{
   if(args.action==='status')return status(g,exec.agent)
   if(args.action==='history'){
    const names=await fs.readdir(g.vault).catch(e=>e.code==='ENOENT'?[]:Promise.reject(e))
    const rows=await Promise.all(names.filter(n=>n.endsWith('.json')).slice(-100).map(async n=>{
     const r=JSON.parse(await fs.readFile(path.join(g.vault,n),'utf8'));return {id:r.id,path:r.path,sha256:r.sha256,action:r.action}
    }));return {status:'verified',versions:rows}
   }
   if(args.action==='read'||args.action==='list'){
    const file=await addressed(g,args.path??g.root)
    if(args.action==='list')return {status:'verified',path:file,entries:(await fs.readdir(file,{withFileTypes:true})).slice(0,150).map(d=>({name:d.name,directory:d.isDirectory()}))}
    const info=await fs.stat(file)
    if(!info.isFile()||!textTypes.has(path.extname(file).toLowerCase())||info.size>256000)
     throw Error('Read bounded text artifacts. Address audio by path and use FL inspect/snapshot for binary projects.')
    const value=new TextDecoder('utf-8',{fatal:true}).decode(await fs.readFile(file))
    if(/[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(value))throw Error('Binary media cannot enter the agent through text reads')
    return {status:'verified',path:file,text:value}
   }
   await taskRoot(g,exec.agent)
   if(args.action==='restore'){
    if(!/^[a-zA-Z0-9-]+$/.test(args.version??''))throw Error('Select a history version id')
    const old=JSON.parse(await fs.readFile(path.join(g.vault,args.version+'.json'),'utf8'))
    const bytes=await fs.readFile(old.blob)
    if(digest(bytes)!==old.sha256)throw Error('Recovery bytes differ from their recorded hash')
    if(old.action==='external-export-before-overwrite')return publishExternal(g,bytes,old.path,exec,'external-file-restore')
    const target=await addressed(g,old.path,true)
    await snapshot(g,target,'before-restore');await fs.mkdir(path.dirname(target),{recursive:true})
    await fs.writeFile(target,bytes);return {status:'verified',path:target,restored_sha256:old.sha256}
   }
   if(args.action==='import'){
    let asset
    if(args.asset_id){
     if(args.source)throw Error('Choose asset_id or source, not both')
     const selected=await executeCli(g,['library','inspect','--id',args.asset_id],exec)
     if(selected.status!=='verified'||!selected.data?.asset)throw Error(selected.data?.error??'Selected library asset cannot be resolved; inspect library status/catalog')
     asset={...selected.data.asset,sha256:selected.data.sha256}
    }
    const source=await addressed(g,asset?.path??args.source),info=await fs.stat(source)
    if(!info.isFile()||!sourceTypes.has(path.extname(source).toLowerCase()))throw Error('Import an existing supported project/media/text file')
    const name=args.name??path.basename(source)
    if(path.basename(name)!==name||path.extname(name).toLowerCase()!==path.extname(source).toLowerCase())throw Error('Import name must be a plain filename with the source extension')
    const folder=path.join(g.root,'inputs');await fs.mkdir(folder,{recursive:true})
    const target=path.join(folder,name);await fs.copyFile(source,target,constants.COPYFILE_EXCL)
    const copiedSha=digest(await fs.readFile(target))
    if(asset&&copiedSha!==asset.sha256)throw Error('Library asset changed while copying; retain this input as unresolved and rebuild/reselect before retrying')
    return {status:'artifact_ready',source,copy:target,sha256:copiedSha,source_preserved:true,copy_read_only:true,
     ...(asset?{library_asset:{id:asset.id,generation:asset.generation,source:asset.source,source_sha256:asset.sha256}}:{})}
   }
   const target=args.action==='export'?null:await addressed(g,args.path,true)
   if(args.action==='write'){
    const extension=path.extname(target).toLowerCase()
    if(!textTypes.has(extension)||typeof args.text!=='string'||Buffer.byteLength(args.text)>2000000)throw Error('Write bounded JSON/text sidecars; binary files use a production tool')
    if(path.extname(target).toLowerCase()==='.json')JSON.parse(args.text.replace(/^\uFEFF/,''))
    await fs.mkdir(path.dirname(target),{recursive:true});const old=await snapshot(g,target,'before-write')
    const temp=target+'.'+randomUUID()+'.tmp';await fs.writeFile(temp,args.text,{flag:'wx'});await fs.rename(temp,target)
    return {status:'artifact_ready',path:target,sha256:digest(args.text),previous_version:old?.id??null}
   }
   if(args.action==='trash'){
    const old=await snapshot(g,target,'trash');if(!old)throw Error('Task file does not exist')
    await fs.unlink(target);return {status:'verified',path:target,recoverable_version:old.id,permanent_delete_available:false}
   }
   if(args.action==='export'){
    const source=await addressed(g,args.source)
    if(!within(norm(source),norm(g.root)))throw Error('Only a task artifact can be exported')
    return publishExternal(g,await fs.readFile(source),args.destination,exec,'external-file-export')
   }
   throw Error('Choose a declared workspace action')
  })
 }
 function runProcess(args,options,signal,{executable=python,input,killTree=false}={}){return new Promise((resolve,reject)=>{
  signal?.throwIfAborted()
  const child=spawn(executable,args,{...options,windowsHide:true,shell:false,stdio:[input===undefined?'ignore':'pipe','pipe','pipe']})
  let stdout=[],stderr=[],size=0,errorSize=0,done=false,stopping=false,stderrTruncated=false
  const stop=()=>{
    if(done||stopping||child.killed||child.exitCode!==null)return
    stopping=true
    if(killTree&&process.platform==='win32'&&child.pid&&process.env.SystemRoot){
      const taskkill=path.join(process.env.SystemRoot,'System32','taskkill.exe')
      const terminator=spawn(taskkill,['/PID',String(child.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'})
      terminator.on('error',()=>child.kill())
      terminator.on('close',code=>{if(code&&!done)child.kill()})
    }else child.kill()
  }
  active.add(stop)
  const timer=setTimeout(stop,300000);signal?.addEventListener('abort',stop,{once:true})
  child.stdout.on('data',chunk=>{size+=chunk.length;if(size>2000000)stop();else stdout.push(chunk)})
  child.stderr.on('data',chunk=>{errorSize+=chunk.length;if(errorSize<=16000)stderr.push(chunk);else stderrTruncated=true})
  const finish=()=>{if(done)return;done=true;clearTimeout(timer);signal?.removeEventListener('abort',stop);active.delete(stop)}
  child.on('error',error=>{finish();reject(error)})
  if(input!==undefined){child.stdin.on('error',()=>{});child.stdin.end(input)}
  child.on('close',code=>{finish();resolve({exit_code:code,stdout:Buffer.concat(stdout).toString('utf8'),stderr:Buffer.concat(stderr).toString('utf8'),stderr_truncated:stderrTruncated,interrupted:signal?.aborted??false})})
 })}
 async function executeCli(g,operation,exec,{agentView=false}={}){
   let argv=operation.slice()
   // Machine-to-machine imports keep legacy fields; only model-facing calls
   // opt into loss-aware output. The Python guard checks the evidence target.
   if(agentView&&!argv.includes('--help')&&!argv.includes('-h')&&argv[0]!=='--version'){
    const has=flag=>argv.some(x=>x===flag||x.startsWith(flag+'='))
    if(!has('--view'))argv.push('--view',argv[0]==='evidence'?'detail':'summary')
    if(!has('--output-budget'))argv.push('--output-budget','6144')
    if(!has('--evidence-dir'))argv.push('--evidence-dir',path.join(g.root,'.evidence'))
   }
   const usesLibrary=argv[0]==='library'&&['search','inspect','audition'].includes(argv[1])
     ||argv[0]==='midi'&&argv.some(x=>x==='--asset'||x.startsWith('--asset='))
   if(argv.some(x=>x==='--catalog'||x.startsWith('--catalog=')))throw Error('The protected preset uses its Host-configured catalog; omit --catalog')
   if(usesLibrary){
    if(!g.libraryCatalog)throw Error('This Session has no Host-configured catalog; recompose the current preset or use imported task inputs')
    argv.push('--catalog',g.libraryCatalog)
   }
   const readonly=mode(exec.agent)==='read-only'
   if(!readonly)await taskRoot(g,exec.agent)
   const policy=path.join(g.control,randomUUID()+'.policy.json')
   await writeNew(policy,{root:g.root,vault:g.vault,readonly,library_catalog:g.libraryCatalog??null,library_roots:g.libraryReadRoots??[]})
   const temp=path.join(g.root,'.runtime');if(!readonly)await fs.mkdir(temp,{recursive:true})
   const result=await runProcess(['-I','-B','-X','utf8','-m','flstudio_cli.guarded',policy,...argv],{
    cwd:(await exists(g.root))?g.root:g.workspace,
    env:{...process.env,PYTHONDONTWRITEBYTECODE:'1',PYTHONUTF8:'1',NoDefaultCurrentDirectoryInExePath:'1',TEMP:temp,TMP:temp,NUMBA_CACHE_DIR:temp}},exec.signal)
   let data;try{data=JSON.parse(result.stdout)}catch{data={schema_version:1,command:operation.slice(0,2).join(' '),
    status:'unknown',reason_code:'protected_cli_output_invalid',data:{message:'No complete CLI receipt was received. An operation may already have completed.',
    next_action:'Inspect the current task artifacts before repeating a write.',stderr:result.stderr}}}
   const receipt={id:randomUUID(),operation:argv,exit_code:result.exit_code,status:data.status,
    interrupted:result.interrupted,output_sha256:digest(result.stdout)}
   await writeNew(path.join(g.control,receipt.id+'.operation.json'),receipt)
   return {...data,protected_workspace:g.root,process:{exit_code:result.exit_code,interrupted:result.interrupted},
    ...(result.stderr?{diagnostic:result.stderr.slice(-3000)}:{}),
    ...(result.stderr_truncated?{diagnostic_truncated:true}:{})}
 }
 async function cli(args,exec){
  const g=await grant(exec.agent)
  if(!Array.isArray(args.args)||!args.args.length||args.args.length>100||!args.args.every(x=>typeof x==='string'&&x.length<32000&&!x.includes('\0')))throw Error('Use a bounded CLI argument array; shell text and environment overrides are unavailable')
  return serial(g.sessionId,()=>executeCli(g,args.args,exec,{agentView:true}))
 }
 function tool(definition){ctx.tools.register({...definition,output:{schema:{type:'object',additionalProperties:true},render:(_a,value)=>text(value)},
  execute:async(args,exec)=>{
   let scope
   try{
    if(shared)scope={task_root:(await grant(exec.agent)).root,mode:mode(exec.agent)}
    const result=await definition.execute(args,exec)
    return shared?{...result,...scope}:result
   }catch(error){
    if(!shared)return fail('fl_workspace_policy',error)
    return {status:'rejected',reason_code:'flow_workspace_policy',error:String(error?.message??error),...scope}
   }
  }})}

 if(!shared){
  tool({name:'workspace_files',description:'Protected FL task files. status gives your root. Originals are read/import only; write JSON/text, version/restore/trash task files. External export requests user approval. No permanent deletion or code execution.',
  parameters:{type:'object',additionalProperties:false,properties:{action:{enum:['status','read','list','write','import','history','restore','trash','export']},path:{type:'string'},text:{type:'string'},source:{type:'string'},asset_id:{type:'string',description:'Import this selected ID from the Host-configured read-only library; omit source.'},name:{type:'string'},version:{type:'string'},destination:{type:'string'}},required:['action']},execute:files})
  tool({name:'flstudio',description:'Run reviewed saved-project FL CLI commands in your protected task workspace. args is an array such as ["project","snapshot","--input","absolute.flp","--focus","channels"]. Use workspace_files for JSON requests and source imports. Outputs must stay in this task; no shell, live API, arbitrary GUI, installation or process overrides.',
  parameters:{type:'object',additionalProperties:false,properties:{args:{type:'array',items:{type:'string'},minItems:1,maxItems:100}},required:['args']},timeoutMs:310000,execute:cli})
 }
 registerFlowTools({resolveRuntime:()=>flowRuntime(config,storage),tool,grant,serial,addressed,exists,mode,taskRoot,runProcess,
  includeHandoff:!shared})
 ctx.on('dispose',()=>{for(const stop of active)stop()})
 if(shared)return

 // This provider error is settled before the native executor receives any call.
 const malformedInputRetryTurn = new WeakMap()
 ctx.on('agent/request-error', async ({agent, turn, failure, retryPolicy, signal}, next) => {
  if (signal.aborted || failure.code !== 'MALFORMED_RESPONSE' ||
      failure.message !== 'DeepSeek Messages stream: tool input is invalid JSON' ||
      retryPolicy?.mode === 'always' || retryPolicy?.maxRetries === 0 ||
      retryPolicy?.retryableCodes?.includes(failure.code) ||
      malformedInputRetryTurn.get(agent) === turn) return next()

  const decision = await next()
  if (decision !== undefined || signal.aborted) return decision
  malformedInputRetryTurn.set(agent, turn)
  return {kind: 'retry'}
 })
 ctx.on('agent/created',async({agent})=>{await grant(agent)})
}
