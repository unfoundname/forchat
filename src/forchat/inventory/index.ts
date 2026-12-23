import {get,post,segment} from '../api'
import type {HostProject,HostRun,HostSession,HostWorkflow,Inventory,Raw} from '../types'

function object(value:unknown):Raw|undefined {
  if(value&&typeof value==='object'&&!Array.isArray(value))return value as Raw
}

function text(value:unknown) {
  if(typeof value==='string'&&value.trim())return value
}

function required(value:unknown,label:string):string {
  const item=text(value)
  if(!item)throw Error('缺少'+label+'，请稍后重试。')
  return item
}

// A broken or unavailable inventory must not look like an empty project.
function records(input:unknown,field:string,resource:string):Raw[] {
  const rows=object(input)?.[field]
  if(!Array.isArray(rows))throw Error(resource+'返回的'+field+'列表无效。')
  const seen=new Set<string>()
  return rows.map(item=>{
    const row=object(item)
    const id=text(row?.id)
    if(!row||!id||seen.has(id))throw Error(resource+'返回的'+field+'标识缺失或重复。')
    seen.add(id)
    return row
  })
}

function session(raw:Raw,projectId:string):HostSession {
  const id=required(raw.id,'会话 ID')
  const ids=raw.runIds??raw.run_ids??[]
  if(!Array.isArray(ids)||ids.some(id=>!text(id)))throw Error('会话的运行列表无效。')
  if((raw.projectId??raw.project_id??projectId)!==projectId)throw Error('会话所属项目不匹配。')
  return {
    id,projectId,title:text(raw.title)??id,workflowId:text(raw.workflowId??raw.workflow_id)??null,
    ...(raw.archiveOnly===true?{archiveOnly:true}:{}),
    runIds:[...new Set<string>(ids)],archived:raw.archived===true||raw.visibility==='archived',raw,
  }
}

function run(raw:Raw,projectId:string):HostRun {
  const id=required(raw.id,'运行 ID')
  if((raw.projectId??raw.project_id??projectId)!==projectId)throw Error('运行所属项目不匹配。')
  const source=object(raw.taskSource)
  const order=raw.order??raw.startedAt
  return {
    id,projectId,title:text(raw.title)??text(raw.task)??id,task:text(raw.task)??'',
    status:text(raw.status)??'unknown',workflowId:text(raw.workflowId??raw.workflow_id)??null,
    order:typeof order==='number'&&Number.isFinite(order)?order:0,
    // The run is archived under sessionId. Its original request may belong
    // to a different discussion or to Dot. Never infer it from the archive.
    sessionId:text(raw.sessionId??raw.session_id),
    sourceSessionId:text(source?.sessionId),sourceMessageId:text(source?.messageId),raw,
  }
}

function project(raw:Raw):HostProject {
  const id=required(raw.id,'项目 ID')
  const maintenance=object(raw.maintenance)
  return {
    id,name:text(raw.name)??id,archived:raw.archived===true,
    sourceBound:maintenance?.sourceBound===true,
    activeRunId:text(maintenance?.activeRunId),acceptedRunId:text(maintenance?.acceptedRunId),
    sessions:records(raw,'sessions','/workspace').map(row=>session(row,id)),
    runs:records(raw,'runs','/workspace').map(row=>run(row,id)),raw,
  }
}

function workflow(raw:Raw):HostWorkflow {
  const id=required(raw.id,'工作流 ID')
  return {id,name:text(raw.name)??id,enabled:raw.enabled===true,raw}
}

export function inventory(workspace:Raw,directory:Raw,catalog:Raw):Inventory {
  // /workspace includes runtime-only batch projects. /projects may already
  // contain a newly registered folder which has no conversation yet.
  const registered=new Map(records(directory,'projects','/projects').map(row=>[String(row.id),row]))
  const projects=records(workspace,'projects','/workspace').map(row=>{
    const id=String(row.id)
    const details=registered.get(id)
    registered.delete(id)
    return project({...details,...row})
  })
  for(const row of registered.values())projects.push(project({...row,sessions:[],runs:[]}))
  const workflows=records(catalog,'templates','/workflow-templates').map(workflow)
  const capabilities=object(workspace.capabilities)
  return {projects:projects.map(project=>({...project,capabilities})),workflows,raw:workspace}
}

export async function loadSources(signal?:AbortSignal):Promise<{directory:Raw;catalog:Raw}> {
  const [directory,catalog]=await Promise.allSettled([get('/projects',signal),get('/workflow-templates',signal)])
  if(directory.status==='rejected')throw directory.reason
  if(catalog.status==='rejected')throw catalog.reason
  return {directory:directory.value,catalog:catalog.value}
}

export async function loadInventory(signal?:AbortSignal):Promise<Inventory> {
  const [workspace,sources]=await Promise.allSettled([get('/workspace',signal),loadSources(signal)])
  if(workspace.status==='rejected')throw workspace.reason
  if(sources.status==='rejected')throw sources.reason
  return inventory(workspace.value,sources.value.directory,sources.value.catalog)
}

function desktop() {
  if(typeof window==='undefined'||window.top!==window||window.forchat?.isElectron!==true)
    throw Error('请在 ForChat 桌面主窗口中操作项目文件夹。')
  return window.forchat
}

export async function chooseFolder():Promise<string|null> {
  const host=desktop()
  if(typeof host.chooseProjectFolder!=='function')throw Error('当前桌面端未提供目录选择功能。')
  const value=await host.chooseProjectFolder()
  return value===null?null:required(value,'项目目录')
}

export async function openFolder(projectId:string):Promise<void> {
  const host=desktop()
  if(typeof host.openProjectFolder!=='function')throw Error('当前桌面端未提供目录打开功能。')
  await host.openProjectFolder(required(projectId,'项目 ID'))
}

export async function createProject(name:string,source:string,mode:'existing'|'empty'):Promise<string> {
  const label=required(name,'项目名称').trim()
  if(Array.from(label).length>50)throw Error('项目名称最多 50 个字符。')
  if(mode!=='existing'&&mode!=='empty')throw Error('请选择项目目录类型。')
  // The server's configured project endpoint binds the directory and
  // registers the project atomically. A name-only request would not do so.
  const result=await post('/projects',{name:label,source:required(source,'项目目录'),mode})
  return required(result.id,'新项目 ID')
}

export async function bindFolder(projectId:string,source:string):Promise<void> {
  await post('/projects/'+segment(required(projectId,'项目 ID'))+'/source',{source:required(source,'项目目录')})
}

export async function createSession(project:Pick<HostProject,'id'|'name'>,workflowId?:string):Promise<string> {
  const body={
    project_id:required(project.id,'项目 ID'),project_name:required(project.name,'项目名称'),title:'新会话',
    ...(workflowId===undefined?{}:{workflow_id:required(workflowId,'工作流 ID')}),
  }
  const result=await post('/sessions',body)
  if(result.project_id!=null&&result.project_id!==project.id)throw Error('新会话所属项目不匹配，请检查所选项目。')
  return required(result.id,'新会话 ID')
}
