import { useLayoutEffect, useRef, useState } from 'react'
import { CheckSquare, ChevronDown, FileCheck2, FolderClosed, ListChecks, Pencil, Play, Square } from 'lucide-react'
import { Menu } from '../../shared/ui'
import type { ChatProps } from '../types'
import { attachmentsThrough,validateCard } from './taskProtocol'
import type { ChatState,TaskState } from './useLiveChat'
import { Acceptance } from './Brief'
import { MessageText } from './MessageText'

export function TaskPanel({id,state,chat,host}:{
  id:string;state:TaskState;chat:ChatState;host:ChatProps
}) {
  const {card,receipt}=state
  const [editing,toggle]=useState(false)
  const panel=useRef<HTMLElement>(null)
  const latest=id===chat.lastUser?.id
  const disabled=chat.disabled||(!latest&&!state.work)
  const mismatch=!!card&&!state.work&&(chat.workflowId!==card.workflowId||!chat.workflow)
  const queued=state.work?.status==='queued'
  const regenerate=<button className="plan-action" disabled={disabled||!chat.workflow} onClick={()=>chat.regenerate(id)}>
    <ListChecks size={14}/>重新整理提议
  </button>
  useLayoutEffect(()=>{
    if(editing)panel.current?.scrollIntoView({block:'nearest'})
  },[editing])
  if(receipt||state.generating)return null
  if(state.work?.status==='cancelled')return <p className="submitted">已撤回排队 {latest&&regenerate}</p>
  if(state.question)return <div className="sample-answer" role="status"><MessageText text={state.question}/></div>
  if(!card)return <>
    <p role="alert" className="attachment-error">{state.issue}</p>
    {latest&&regenerate}
  </>
  const available=attachmentsThrough(chat.history??[],id)
  const selected=card.source.attachmentIds
  const names=available.filter(f=>selected.includes(f.id)).map(f=>f.name)
  const issue=validateCard(card)
  const reason=state.uncertain?'启动结果尚未确认，重试沿用原请求。':
    queued?'已排队 · '+(state.work?.follow?'前序验收后接续新版本':'等待本项目当前运行结束'):
    state.work?.status==='starting'?'服务端正在启动任务':
    state.work?.status==='blocked'?state.work.issue:
    state.work?(state.dirty?'有尚未保存的修改':'提议已保存'):
    !latest?'会话已有更新，服务端只允许从最新消息确认。':
    mismatch?'当前工作流已变化，请按新工作流重新整理提议。':
    state.waiting?'待执行 · 尚未进入服务端队列。前一轮结束后请手动启动。':'提议仅在当前窗口保留，已保存的原消息可重新整理。'
  const originIssue=chat.baseError(state.base)
  function save() {
    if(!issue)chat.saveProposal(id,()=>toggle(false))
  }
  return <section className="pending-task host-proposal" ref={panel} aria-label="需求提议">
    <header>
      <ListChecks size={16}/><b>需求提议</b>
      <span className="truncate" title={card.workflowId}>{host.workflows.find(w=>w.id===card.workflowId)?.name??card.workflowId}</span>
    </header>
    {editing?<div className="plan-editor">
      <label>任务名称<input value={card.title} disabled={disabled} onChange={e=>chat.update(id,{title:e.target.value})}/></label>
      <label>执行要求<textarea rows={2} value={card.requirements} disabled={disabled} onChange={e=>chat.update(id,{requirements:e.target.value})}/></label>
      <label>验收条件<textarea rows={2} value={card.acceptance} disabled={disabled} onChange={e=>chat.update(id,{acceptance:e.target.value})}/></label>
      <div><span>起始版本</span><Menu label="选择提议起始版本" align="left" className="plan-action"
        choices={chat.baseChoices(state.base,base=>chat.update(id,{},base))}>
        <span className="truncate">{chat.baseLabel(state.base)}</span><ChevronDown size={13}/>
      </Menu></div>
      {!!available.length&&<div><span>本轮输入</span>
        <div>{available.map((file,index)=>{
          const chosen=selected.includes(file.id)
          const Mark=chosen?CheckSquare:Square
          const duplicate=available.filter(f=>f.name===file.name).length>1
          const name=file.name+(duplicate?' · 第 '+available.slice(0,index+1).filter(f=>f.name===file.name).length+' 份':'')
          return <button className="plan-action" key={file.id} disabled={disabled} aria-pressed={chosen} title={name}
            onClick={()=>chat.update(id,{source:{...card.source,attachmentIds:chosen?selected.filter(item=>item!==file.id):[...selected,file.id]}})}>
            <Mark size={14}/><span className="truncate">{name}</span>
          </button>
        })}</div>
      </div>}
    </div>:<>
      <h3>{card.title}</h3>
      {card.requirements!==card.title&&<MessageText text={card.requirements}/>}
      <Acceptance text={card.acceptance} limit={3}/>
      <div className="plan-base"><FolderClosed size={14}/><span>{chat.baseLabel(state.base)}</span>
        <span>{names.length?'交接 '+names.join('、'):'无随附原件'}</span>
      </div>
    </>}
    {card.excluded.filter(f=>!selected.includes(f.id)).map(file=><small key={file.id}>已排除 {file.name} · {file.quote}</small>)}
    {reason&&<p className="host-task-note" role="status">{reason}</p>}
    {(state.issue||issue||originIssue)&&<p role="alert">{state.issue||issue||originIssue}</p>}
    {state.waiting&&host.project.activeRunId&&<button className="plan-action" onClick={()=>host.openRun(host.project.activeRunId!,'graph')}>查看正在执行的任务</button>}
    {queued&&<footer>
      {host.project.activeRunId&&<button className="plan-action" onClick={()=>host.openRun(host.project.activeRunId!,'graph')}>查看前序运行</button>}
      <button className="plan-action" disabled={disabled} onClick={()=>chat.cancel(id)}>撤回排队</button>
    </footer>}
    {!queued&&state.work?.status!=='starting'&&(latest||state.uncertain||state.work)&&<footer>
      {!state.uncertain&&!mismatch&&<button className="plan-action" disabled={disabled||editing&&!!issue}
        onClick={()=>editing?save():toggle(true)}>
        {editing?<FileCheck2 size={15}/>:<Pencil size={14}/>}{editing?'保存提议':'调整提议'}
      </button>}
      {mismatch?regenerate:<button className="plan-action start-plan" disabled={chat.disabled||!!issue||!!originIssue&&!state.uncertain}
        onClick={()=>{toggle(false);chat.start(id)}}>
        <Play size={14}/>{state.submitted?'重试启动':'开始执行'}
      </button>}
    </footer>}
  </section>
}
