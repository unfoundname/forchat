import {useState} from 'react'
import {ArrowUpRight, CircleCheck, ListTodo, Minus, Plus, SquareTerminal, AlarmClock} from 'lucide-react'
import {object,strings} from '../workflows/model'
import type {Raw} from '../types'
import type {RunGraph} from './useRunGraph'
import {statusName,string,timeLabel,wakeName} from './projection'
import './taskBoard.css'

const states:Record<string,string>={ready:'待认领',blocked:'等待合入',claimed:'已认领',delivered:'待合入',merged:'已合入',repair:'待处理'}
const label=(key:string)=>Object.hasOwn(states,key)?states[key]:statusName(key)
const rows=(v:unknown):Raw[]=>Array.isArray(v)?v.filter(row=>!!object(row)):[]
const elapsed=(v:unknown)=>typeof v==='number'&&Number.isFinite(v)?(v>=60?Math.floor(v/60)+' 分 '+Math.floor(v%60)+' 秒':v.toFixed(1)+' 秒'):''
export const hasBoard=(g?:RunGraph)=>!!g&&(!!rows(g.board).length||!!rows(g.backgroundJobs).length)

export function TaskBoard({graph,inspect}:{graph:RunGraph;inspect:(id:string)=>void}){
  const [expanded,toggle]=useState('')
  const cards=rows(graph.board)
  const jobs=rows(graph.backgroundJobs)
  const names=new Map(graph.nodes.map(n=>[string(n.id),string(n.name)||string(n.assignmentName)]))
  const events=graph.nodes.flatMap(n=>{
    const event=object(n.lastWake)
    return event?[{id:string(n.id),event}]:[]
  }).sort((a,b)=>Number(b.event.at)-Number(a.event.at))
  function workerLink(value:unknown){
    const id=string(value)
    if(!id)return null
    if(!names.has(id))return <span>{id}</span>
    return <button className="fc-board-owner" aria-label={'定位 '+id} onClick={()=>inspect(id)}>
      <span>{names.get(id)||id}</span>{names.get(id)&&<small>{id}</small>}<ArrowUpRight size={14}/></button>
  }
  return <section className="fc-task-board" aria-label="共享任务板">
    {!!cards.length&&<section className="fc-board-items">
      <header><ListTodo size={17}/>共享任务板 <small>{cards.length} 项</small></header>
      <div className="fc-board-counts">
        {Object.keys(states).map(key=>{
          const n=cards.filter(row=>row.state===key).length
          return n?<span key={key} data-phase={key}>{label(key)} <b>{n}</b></span>:null
        })}
      </div>
      {cards.map(row=>{
        const id=string(row.workId)
        const open=id===expanded
        const deps=strings(row.after)
        const scopes=strings(row.writeScopes)
        return <article key={id} data-work-id={id} data-phase={string(row.state)}>
          <div className="fc-board-line">
            <span className="fc-board-phase">{row.state==='merged'&&<CircleCheck size={13}/>}{label(string(row.state))}</span>
            <button aria-label={open?'收起任务范围':'查看任务范围'} aria-expanded={open} onClick={()=>toggle(open?'':id)}>
              <span>{string(row.title)||id}</span>{open?<Minus size={14}/>:<Plus size={14}/>}
            </button>
            {workerLink(row.owner)}
          </div>
          <div className="fc-board-meta"><span>{id}</span>{!!deps.length&&<span>前置任务 {deps.join('、')}</span>}
            {typeof row.claimedAt==='number'&&<span>{timeLabel(row.claimedAt)} 认领</span>}</div>
          {open&&<div className="fc-board-scope">
            <p>{string(row.title)}</p>
            <small>发布者 {string(row.parent)}{typeof row.revision==='number'&&' · 版本 '+row.revision}</small>
            {!!scopes.length&&<p>预计写入 {scopes.join('、')}</p>}
            {strings(row.targets).map(name=><div key={name}>{name}</div>)}
          </div>}
        </article>
      })}
    </section>}
    {(!!jobs.length||!!events.length)&&<aside>
      {!!jobs.length&&<><header><SquareTerminal size={16}/>后台命令 <small>{jobs.length} 条</small></header>
        {[...jobs].reverse().map(job=><article key={string(job.id)} data-phase={string(job.state)}>
          <div className="fc-board-line"><b>{string(job.command)||string(job.id)}</b>
            <span className="fc-board-phase">{statusName(string(job.state))}</span></div>
          <div className="fc-board-meta">{string(job.id)} {elapsed(job.elapsed)} {typeof job.exitCode==='number'&&'退出码 '+job.exitCode}</div>
          {workerLink(job.workerId)}
        </article>)}</>}
      {!!events.length&&<><header><AlarmClock size={16}/>最近唤醒</header>
        {events.map(({id,event})=><article key={id}>
          <div className="fc-board-line"><span>{wakeName(string(event.reason))}</span><small>{timeLabel(event.at)}</small></div>
          <div className="fc-board-line">{workerLink(id)}<small>等待 {elapsed(event.elapsed)}</small></div>
        </article>)}</>}
    </aside>}
  </section>
}
