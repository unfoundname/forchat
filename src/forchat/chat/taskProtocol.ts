import type { HostProject, HostSession, HostWorkflow, Raw } from '../types'
import type { HandoffAttachment } from '../../files/protocol'
import { get, post, segment } from '../api'
import { parseAttachments, type SavedAttachment } from './attachmentProtocol'

export type Activity={tool:string;subject:string;ok:boolean}
export type SessionPlan={summary:string;mode?:string;activity:Activity[]
  assignments:{template:string;task:string;acceptance:string}[]}
export type ChatMessage={
  id:string
  role:'user'|'assistant'|'system'
  text:string
  attachments:SavedAttachment[]
  reasoning?:string
  preparing?:boolean
  workError?:string
  agent?:boolean
  replyTo?:string
  agentBase?:{baseRunId:string|null}
  activity?:Activity[]
}
export type Base={baseRunId:null;baseMode:'working-directory'}|{baseRunId:string;baseMode?:never}
export type Source={sessionId:string;messageId:string;attachmentIds:string[]}
export type Card={
  title:string;requirements:string;acceptance:string
  source:Source;workflowId:string
  excluded:{id:string;name:string;quote:string}[]
}
export type SavedWork={id:string;sessionPlan?:SessionPlan;reasoning?:string;revision:number;status:string;runId?:string;issue?:string;position?:number;follow?:boolean}
export type Proposal=({status:'ready';card:Card}|{status:'needs_input';question:string})&{work?:SavedWork;reasoning?:string}
export type StartBody=Omit<Card,'excluded'> & Base & {requestId:string;requireLatestSource:true}
export type Receipt={id:string;status?:string}

const isObject=(obj:unknown):obj is Raw=>!!obj&&typeof obj==='object'&&!Array.isArray(obj)
const present=(s:unknown):s is string=>typeof s==='string'&&s.trim().length>0
const messagesPath=(id:string)=>'/sessions/'+segment(id)+'/messages'
const projectPath=(id:string)=>'/projects/'+segment(id)

function actions(rows:unknown):Activity[] {
  return Array.isArray(rows)?rows.filter(row=>isObject(row)&&row.type==='session_action'&&present(row.tool)&&
    typeof row.subject==='string'&&typeof row.ok==='boolean').map(({tool,subject,ok})=>({tool,subject,ok})):[]
}

function plan(value:unknown):SessionPlan|undefined {
  if(!isObject(value)||!present(value.summary))return
  const {summary,mode,assignments}=value
  return {summary,mode:present(mode)?mode:undefined,activity:actions(value.activity),
    assignments:Array.isArray(assignments)?assignments.filter(row=>isObject(row)&&present(row.template)&&
      present(row.task)&&present(row.acceptance)).map(({template,task,acceptance})=>({template,task,acceptance})):[]}
}

function parseMessage(raw:unknown):ChatMessage {
  if(!isObject(raw)||!present(raw.id)||typeof raw.text!=='string'||
    raw.role!=='user'&&raw.role!=='assistant'&&raw.role!=='system')throw Error('服务端返回的会话消息不完整。')
  const thought=raw.role==='assistant'?raw.reasoning??raw.reasoning_content:raw.role==='user'?raw.workReasoning:undefined
  return {id:raw.id,text:raw.text,role:raw.role,attachments:parseAttachments(raw.attachments),
    ...(present(thought)?{reasoning:thought}:{}),
    ...(isObject(raw.draftSubmission)&&raw.draftSubmission.agent===true?{agent:true}:{}),
    ...(raw.role==='assistant'&&present(raw.reply_to)?{replyTo:raw.reply_to}:{}),
    ...(raw.role==='assistant'&&isObject(raw.agentBase)&&(raw.agentBase.baseRunId===null||present(raw.agentBase.baseRunId))?
      {agentBase:{baseRunId:raw.agentBase.baseRunId}}:{}),
    ...(raw.events||raw.agentActivity?{activity:actions(raw.role==='assistant'?raw.events:raw.agentActivity)}:{}),
    ...(isObject(raw.pendingWork)?{preparing:true}:{}),...(present(raw.workError)?{workError:raw.workError}:{})}
}

export async function submitDraft(session:HostSession, saved:{requestId:string;draftVersion:number},agent=false) {
  const {projectId,workflowId}=session
  const raw=await post(messagesPath(session.id),{...saved,submitDraft:{projectId,workflowId,...(agent?{agent:true}:{})}})
  if(raw.requestId!==saved.requestId||!isObject(raw.draftSubmission)||raw.draftSubmission.projectId!==projectId||
      (agent&&raw.draftSubmission.agent!==true)||raw.draftSubmission.workflowId!==workflowId||raw.draftSubmission.version!==saved.draftVersion||raw.role!=='user')
    throw Error('服务端未确认本次草稿，请核对会话。')
  return parseMessage(raw)
}

export async function messages(sid:string,signal:AbortSignal) {
  const raw=await get(messagesPath(sid),signal)
  if(!Array.isArray(raw?.messages))throw Error('未能读取完整消息，请重试。')
  // Internal session summaries are material for the provider, not replies.
  const items=raw.messages.filter(m=>!isObject(m)||!m.session_context).map(parseMessage)
  if(new Set(items.map(row=>row.id)).size!==items.length)throw Error('消息记录重复，请重试。')
  const work:Record<string,{base:Base;card?:Card;question?:string;work:SavedWork;receipt?:Receipt}>={}
  for(const item of Array.isArray(raw.work)?raw.work:[]) {
    if(!isObject(item)||!isObject(item.source)||!isObject(item.base)||item.source.sessionId!==sid)continue
    const id=item.source.messageId
    if(!present(id)||!items.some(m=>m.id===id&&m.role==='user'))continue
    const saved=workIdentity(item)
    const base:Base=present(item.base.baseRunId)?{baseRunId:item.base.baseRunId}:{baseRunId:null,baseMode:'working-directory'}
    if(item.status==='cancelled'){work[id]={base,work:saved};continue}
    const proposal=readProposal({...item,status:item.status==='needs_input'?'needs_input':'ready'},sid,items,id)
    work[id]=proposal.status==='needs_input'?{question:proposal.question,base,work:saved}:
      {card:proposal.card,base,work:saved,receipt:saved.runId?{id:saved.runId}:undefined}
  }
  return {items,work}
}

export async function record(sid:string,text:string,attachments:HandoffAttachment[],history:ChatMessage[],
  submission?:{requestId:string;draftVersion:number}) {
  const response=await post(messagesPath(sid),{role:'user',text,attachments,...submission})
  const item=parseMessage(response)
  // The server redacts names, materialises text, and allocates fresh IDs.
  const existing=new Set(history.flatMap(m=>m.attachments.map(f=>f.id)))
  if(response.session_context||item.role!=='user'||item.text!==text.trim()||history.some(m=>m.id===item.id)||
    item.attachments.length!==attachments.length||attachments.some((sent,i)=>{
      const received=item.attachments[i]
      return received.kind!==sent.kind||existing.has(received.id)||
        sent.kind==='text'&&sent.text!==received.text
    }))
    throw Error('服务端回执与发送内容不符，请先核对会话记录。')
  return item
}

// /task-start enforces the current binding, with this fallback for an unbound session.
export function binding(session:HostSession) {
  return session.workflowId??'project-maintenance'
}
export function enabled(workflows:HostWorkflow[],id:string) {
  return workflows.find(workflow=>workflow.id===id&&workflow.enabled)
}
export function validateCard(card:Card) {
  for(const [key,label,max] of [['title','任务名称',120],['requirements','执行要求',6000],['acceptance','验收条件',4000]] as const) {
    if(!present(card[key])||Array.from(card[key]).length>max)return '请填写'+label+'，最多 '+max+' 字。'
  }
  const ids=card.source.attachmentIds
  if(ids.length>40||new Set(ids).size!==ids.length)return '原件选择不可重复，最多交接 40 份。'
}

export function attachmentsThrough(history:ChatMessage[],messageId:string) {
  const index=history.findIndex(m=>m.id===messageId&&m.role==='user')
  return history.slice(0,index+1).flatMap(m=>m.role==='user'?m.attachments:[])
}

export async function propose(project:HostProject,session:HostSession,history:ChatMessage[],messageId:string,base:Base,
  links:Raw={}):Promise<Proposal> {
  if(session.projectId!==project.id)throw Error('会话不属于当前项目。')
  const sessionId=session.id
  const persist=project.capabilities?.savedWork===true
  const raw=await post(projectPath(project.id)+'/task-draft',{sessionId,messageId,...base,...(persist?{persist,...links}:{})})
  if(!persist)return {...readProposal(raw,sessionId,history,messageId),
    ...(present(raw.reasoning)?{reasoning:raw.reasoning}:{})}
  const work=workIdentity(raw.work)
  if(!isObject(raw.work))throw Error('提议尚未保存。')
  return {...readProposal(raw.work,sessionId,history,messageId),work}
}

function readProposal(raw:Raw,sessionId:string,history:ChatMessage[],messageId:string):Proposal{
  if(raw?.status==='needs_input'&&present(raw.question))return {status:'needs_input',question:raw.question}
  if(raw?.status!=='ready'||!isObject(raw.workflow)||!present(raw.workflow.id))
    throw Error('服务端没有返回可执行的任务提议。')
  const source=raw.source
  // The server can select originals from previous turns. Never send local ids,
  // attachments from other sessions, or files the proposal excluded.
  const ids=new Set(attachmentsThrough(history,messageId).map(file=>file.id))
  if(!isObject(source)||source.sessionId!==sessionId||source.messageId!==messageId||
    !Array.isArray(source.attachmentIds)||!source.attachmentIds.every(id=>typeof id==='string'&&ids.has(id)))
    throw Error('提议的消息或原件来源与当前会话不一致，请核对当前会话后重试。')
  const excluded=Array.isArray(raw.excludedOriginals)?raw.excludedOriginals.flatMap(row=>
    isObject(row)&&present(row.id)&&present(row.name)&&present(row.quote)?[{id:row.id,name:row.name,quote:row.quote}]:[]):[]
  if(!present(raw.title)||!present(raw.requirements)||!present(raw.acceptance))throw Error('提议缺少任务名称、执行要求或验收条件。')
  const card:Card={
    title:raw.title,requirements:raw.requirements,acceptance:raw.acceptance,
    workflowId:raw.workflow.id,source:{sessionId,messageId,attachmentIds:source.attachmentIds},excluded,
  }
  const invalid=validateCard(card)
  if(invalid)throw Error(invalid)
  return {status:'ready',card}
}

function workIdentity(item:unknown):SavedWork {
  if(!isObject(item)||!present(item.id)||!present(item.status)||typeof item.revision!=='number'||!Number.isSafeInteger(item.revision))
    throw Error('服务端未返回已保存的提议版本。')
  return {id:item.id,revision:item.revision,status:item.status,
    ...(present(item.reasoning)?{reasoning:item.reasoning}:{}),
    ...(item.sessionPlan?{sessionPlan:plan(item.sessionPlan)}:{}),issue:present(item.error)?item.error:undefined,
    runId:present(item.runId)?item.runId:undefined,follow:item.followPrevious===true}
}

export async function changeWork(pid:string,work:SavedWork,card?:Card,base?:Base) {
  const data=card?{title:card.title,requirements:card.requirements,acceptance:card.acceptance,
    attachmentIds:card.source.attachmentIds,...base}:{}
  const result=await post(projectPath(pid)+'/task-draft',{action:card?'save':'cancel',
    workId:work.id,revision:work.revision,...data})
  const saved=workIdentity(result.work)
  if(saved.id!==work.id||saved.revision!==work.revision+1)throw Error('需求版本不符，请核对保存结果。')
  return saved
}

export async function startWork(pid:string,work:SavedWork,followPrevious:boolean) {
  const response=await post(projectPath(pid)+'/task-start',{workId:work.id,revision:work.revision,followPrevious})
  if(response.queued===true&&response.workId===work.id&&response.revision===work.revision){
    return {queued:true as const,position:typeof response.position==='number'?response.position:undefined}
  }
  if(!present(response.id)||response.project_id!=null&&response.project_id!==pid)throw Error('未收到有效的项目运行编号。')
  return {queued:false as const,id:response.id,status:present(response.status)?response.status:undefined}
}

export function startBody(card:Card,base:Base):StartBody {
  const invalid=validateCard(card)
  if(invalid)throw Error(invalid)
  const {title,requirements,acceptance,source,workflowId}=card
  return {
    title:title.trim(),requirements:requirements.trim(),acceptance:acceptance.trim(),
    source:{...source,attachmentIds:[...source.attachmentIds]},workflowId,
    ...base,requestId:crypto.randomUUID(),requireLatestSource:true,
  }
}

export async function startTask(pid:string,body:StartBody):Promise<Receipt> {
  const result=await post(projectPath(pid)+'/task-start',body)
  // session_id identifies the archive session, not necessarily the source.
  if(!present(result?.id)||result.project_id!=null&&result.project_id!==pid||
    result.workflow_id!=null&&result.workflow_id!==body.workflowId)
    throw Error('未收到可核对的运行编号，请用同一请求重试。')
  return {id:result.id,status:present(result.status)?result.status:undefined}
}
