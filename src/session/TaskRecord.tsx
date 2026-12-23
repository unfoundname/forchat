import { useLayoutEffect, useRef, useState } from 'react'
import { ChevronDown, FileCheck2, GitBranch, ListChecks, Pencil, Play, Square, SquareCheck } from 'lucide-react'
import { usePreference, hasPendingConflict, revealConflict } from '../shared/preferences'
import { Menu } from '../shared/ui'
import { validateForChat } from '../files/protocol'
import type { Run } from '../data/runs'
import type { ConversationStore, Turn } from './model'
import { inputsFor } from './plan'
import { runChoice } from './runtime'
import './tasks.css'

export function TaskRecord({run,store}:{run:Run;store:ConversationStore}) {
  const base=store.records.find(r=>r.id===run.baseRunId)
  const inputs=store.filesFor(run.id).filter(f=>f.origin==='user')
  const checks=run.acceptance??run.workers[0].checks??[]
  return <div className="submitted task-record">
    {run.submittedAt!=null&&<>
      <small>起始版本</small>
      <span className="record-base"><GitBranch size={13}/>{base?.title??'当前工作目录'}</span>
    </>}
    <small>下发需求原文</small><p>{run.workers[0].instruction}</p>
    {checks.length>0&&<><small>验收条件</small>
      <ol>{checks.map((check,i)=><li key={i}>{check}</li>)}</ol>
    </>}
    {inputs.length>0&&<><small>执行输入</small>
      {inputs.map(file=>{
        const recipients=run.workers.filter(w=>w.inputIds?.includes(file.id)??!w.parent)
        return <p key={file.id}>{file.name}　{recipients.length===1?recipients[0].name:recipients.length+' 个实例'}</p>
      })}
    </>}
    {!!run.events?.length&&<details className="event-history">
      <summary><ChevronDown size={14}/>执行记录 {run.events.length}</summary>
      {run.events.map((e,i)=><p key={i}><time>{new Date(e.at).toLocaleTimeString('zh-CN',{hour12:false})}</time>{e.text}</p>)}
    </details>}
  </div>
}

export function PendingTask({turn,store,started}:{turn:Turn;store:ConversationStore;started:(r:Run)=>void}) {
  const run=turn.prepared!
  const proposal=turn.proposal!
  const files=inputsFor(turn,store.inbox[run.sessionId!]??[])
  const candidates=store.records.filter(r=>(r.projectId?r.projectId===run.projectId:r.project===run.project)&&store.accepted.includes(r.id))
  const [editing,toggle]=useState(false)
  const [showChecks,expand]=useState(false)
  const panel=useRef<HTMLElement>(null)
  useLayoutEffect(()=>{
    if(editing||showChecks) panel.current?.scrollIntoView({block:'nearest'})
  },[editing,showChecks])
  const [pending,loading]=useState(false)
  const [message,fail]=useState('')
  const lock=useRef(false)
  const [draft,save]=usePreference('proposal.'+turn.id,{
    title:proposal.title,requirements:proposal.requirements??proposal.original,
    acceptance:proposal.acceptance.join('\n'),baseRunId:run.baseRunId,
    attachmentIds:files.map(f=>f.id),shareInputs:false,
  })
  const base=candidates.find(c=>c.id===draft.baseRunId)
  const accepted=draft.acceptance.split('\n').map(s=>s.trim()).filter(Boolean)
  const disabled=pending||!accepted.length||!draft.requirements.trim()||!draft.title.trim()
  async function submit(defer=false) {
    if(lock.current)return
    lock.current=true
    loading(true);fail('')
    try {
      const selected=files.filter(file=>draft.attachmentIds.includes(file.id))
      if(selected.length!==draft.attachmentIds.length)throw new Error('部分附件已不可用，请重新选择本轮输入。')
      await validateForChat(selected)
      if(hasPendingConflict('proposal.'+turn.id))return revealConflict('proposal.'+turn.id)
      const next=store.saveProposal(run.sessionId!,turn.id,{...draft,acceptance:accepted},defer)
      if(defer)toggle(false)
      else started(next)
    } catch(error) {
      fail(error instanceof Error && !(error instanceof DOMException)?error.message:'派工未能保存。请检查本机存储空间后重试。')
    } finally {
      loading(false)
      lock.current=false
    }
  }
  const direct=run.workers.filter(w=>w.parent===run.workers[0].id&&!w.auxiliary)
  const structured=run.workflowId==='requirement-driven'&&direct.length>0
  return <section className="pending-task" aria-label="需求提议" ref={panel}>
    <header><ListChecks size={17}/><b>需求提议</b><span className="truncate">建议使用 {run.workflow}　v{run.workflowVersion}</span></header>
    {editing?<div className="plan-editor">
      <label>任务名称<input value={draft.title} onChange={e=>save({...draft,title:e.target.value})}/></label>
      <label>执行要求<textarea rows={2} value={draft.requirements} onChange={e=>save({...draft,requirements:e.target.value})}/></label>
      <label>验收条件<textarea rows={2} placeholder="每行一项" value={draft.acceptance} onChange={e=>save({...draft,acceptance:e.target.value})}/></label>
      <div><span>起始版本</span><Menu label="选择起始版本" className="plan-action" align="left" choices={[
        {label:'当前工作目录',selected:!draft.baseRunId,action:()=>save({...draft,baseRunId:undefined})},
        ...candidates.map(c=>({key:c.id,label:runChoice(c,candidates),selected:base===c,action:()=>save({...draft,baseRunId:c.id})})),
      ]}><span className="truncate">{base?.title??'当前工作目录'}</span><ChevronDown size={14}/></Menu></div>
      {files.length>0&&<div><span>本轮输入</span><div>
        {files.map(f=>{
          const included=draft.attachmentIds.includes(f.id)
          const Mark=included?SquareCheck:Square
          return <button key={f.id} aria-pressed={included} className="plan-action" onClick={()=>
            save({...draft,attachmentIds:included?draft.attachmentIds.filter(id=>id!==f.id):[...draft.attachmentIds,f.id]})}>
            <Mark size={15}/><span className="truncate">{f.name}</span>
          </button>
        })}
        {draft.attachmentIds.length>0&&<button className="plan-action" aria-pressed={draft.shareInputs}
          onClick={()=>save({...draft,shareInputs:!draft.shareInputs})}>
          {draft.shareInputs?<SquareCheck size={15}/>:<Square size={15}/>}同步给执行子项
        </button>}
      </div></div>}
    </div>:<>
      <h3>{draft.title}</h3>
      {structured?<div className="proposed-groups">
        {direct.map(w=>{
          const names=run.workers.filter(c=>c.parent===w.id).map(c=>c.task)
          return <div key={w.id}><b>{w.task}</b>{names.length>0&&<span>{names.join('、')}</span>}</div>
        })}
      </div>:draft.requirements!==draft.title&&<p>{draft.requirements}</p>}
      <div className="plan-checks"><small>验收条件</small>
        <ol>{(showChecks?accepted:accepted.slice(0,3)).map((check,i)=><li key={i}>{check}</li>)}</ol>
        {accepted.length>3&&<button className="expand-checks" aria-expanded={showChecks} onClick={()=>expand(!showChecks)}>
          {showChecks?'收起条件':'查看全部 '+accepted.length+' 项'}<ChevronDown size={13}/>
        </button>}
      </div>
      <div className="plan-base"><GitBranch size={14}/><span className="truncate">{base?.title??'当前工作目录'}</span>
        {files.length>0&&<span>{draft.attachmentIds.length} 份输入 · {draft.shareInputs?'含执行子项':'仅主控'}</span>}</div>
    </>}
    <footer>
      <button className="plan-action" disabled={pending||editing&&disabled} onClick={()=>editing?void submit(true):toggle(true)}>
        {editing?<FileCheck2 size={15}/>:<Pencil size={14}/>}{editing?'保存提议':'调整提议'}
      </button>
      <button className="plan-action start-plan" disabled={disabled} onClick={()=>void submit()}>
        <Play size={14}/>开始执行
      </button>
    </footer>
    {message&&<p role="alert">{message}</p>}
  </section>
}

