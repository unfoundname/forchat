import {DisclosureSummary} from '../Disclosure'
import { useState } from 'react'
import { Check, Copy, Download, Search } from 'lucide-react'
import { copyText, menuFor } from '../../shared/context'
import { Problem } from './WorkerDetails'
import { segment } from '../api'
import type { HostWorkflow, Raw } from '../types'
import { object as record, text } from './model'
import { useRead } from './read'
import { StartEvaluation } from './WorkflowActions'
import './evaluations.css'

const number=(value:unknown)=>typeof value==='number'&&Number.isFinite(value)?value:undefined
const object=(value:unknown):Raw=>record(value)??{}
const rows=(value:unknown):Raw[]=>Array.isArray(value)?value.map(object):[]
const duration=(seconds:unknown)=>number(seconds)==null?'':Number(seconds).toLocaleString('zh-CN',{maximumFractionDigits:2})+' 秒'
const date=(time:unknown)=>number(time)==null?'':new Date(Number(time)*1000).toLocaleString('zh-CN',{hour12:false})
const labels:Record<string,string>={
  running:'运行中',interrupted:'已中断',error:'错误',failed:'失败',passed:'通过',pass:'通过',fail:'未通过',
  blocked:'受阻',no_progress:'未改善',inconclusive:'证据不足',environment_error:'环境错误',skip:'跳过',
  regressed:'有退步',improved:'有改善',unchanged:'未变化',configuration:'配置检查',integration:'联合验证',
}
const caption=(value:unknown)=>Object.hasOwn(labels,text(value))?labels[text(value)]:text(value)
const title=(job:Raw)=>job.mode==='package'?'整包验证':[text(job.worker),text(job.case)].filter(Boolean).join(' / ')
const validId=(id:unknown)=>typeof id==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(id)

function sameSubject(a:Raw,b:Raw) {
  if(a.workflow!==b.workflow||a.mode!==b.mode||a.worker!==b.worker||a.case!==b.case)return false
  return a.mode==='package'?a.worker==null&&a.case==null:a.mode==='worker'&&!!text(a.worker)&&!!text(a.case)
}
function stageMatches(a:Raw,b:Raw) {
  if(!text(a.name)||!text(a.scope)||!text(a.model)||!text(a.kind)||
    a.name!==b.name||a.kind!==b.kind||a.scope!==b.scope||a.model!==b.model)return false
  const ids=(stage:Raw)=>rows(stage.attempts).map(r=>text(r.fixture_id)).sort()
  const current=ids(a),previous=ids(b)
  return current.length>0&&current.length===previous.length&&current.every((id,i)=>!!id&&id===previous[i])
}

function CheckList({checks}:{checks:Raw[]}) {
  if(!checks.length)return <p>未返回检查项</p>
  return <ul>{checks.map((row,i)=><li key={i}>
    <span>{text(row.name)}</span><b>{caption(row.status)||'未记录'}</b>
    {(row.observed!=null||row.limit!=null)&&<small>实际 {number(row.observed)??'未知'}　限制 {number(row.limit)??'未知'}</small>}
    {(text(row.error)||text(row.stderr))&&<pre>{text(row.error)||text(row.stderr)}</pre>}
  </li>)}</ul>
}

function Attempt({item,path,compared}:{item:Raw;path:string;compared:boolean}) {
  const evidence=object(item.evaluation)
  const metrics=object(evidence.metrics)
  const current=[...rows(object(item.checks).checks),...rows(item.runtime_checks)]
  const worker=object(item.worker)
  const files=rows(item.files)
  return <details className="fe-attempt">
    <DisclosureSummary><span>{text(item.fixture_id)||'未命名案例'}</span>
      <small>{duration(item.wall_seconds)}</small><b>{caption(item.outcome)||'未记录结果'}</b>
    </DisclosureSummary>
    <section>
      {text(object(item.input).task)&&<p>{text(object(item.input).task)}</p>}
      <div className="fe-line">
        {text(worker.status)&&<span>执行状态　{caption(worker.status)}</span>}
        {text(object(worker.report).verdict)&&<span>Worker 自报　{caption(object(worker.report).verdict)}</span>}
        {text(evidence.verdict)&&<span>独立评测　{caption(evidence.verdict)}</span>}
        {number(metrics.tokens)!=null&&<span>{Number(metrics.tokens).toLocaleString()} tokens</span>}
        {number(metrics.cost_usd)!=null&&<span>{number(metrics.cost_usd)} USD</span>}
      </div>
      {text(evidence.error)&&<p>{text(evidence.error)}</p>}
      <div className="fe-checks">
        {compared&&<div><h4>基准检查</h4><CheckList checks={rows(item.previous_checks)}/></div>}
        <div><h4>本次检查</h4><CheckList checks={current}/></div>
      </div>
      {files.length>0&&<h4>评测文件</h4>}
      {files.map((file,i)=><div className="fe-file" key={i}>
        <a href={path+'/'+i} download rel="noreferrer" title="下载评测文件"
          onContextMenu={e=>menuFor(e,[{label:'复制文件名',icon:Copy,action:()=>copyText(text(file.path))}])}>
          <Download size={14}/>{text(file.path)||'文件 '+(i+1)}
        </a>
        {text(file.preview)&&<details><DisclosureSummary>查看文本{file.truncated===true&&'片段'}</DisclosureSummary>
          <pre>{text(file.preview)}</pre></details>}
      </div>)}
    </section>
  </details>
}

function Report({jobs,job,root}:{jobs:Raw[];job:Raw;root:string}) {
  const id=text(job.id)
  const path=root+'/evaluations/'+segment(id)
  const report=useRead(path,true,job.status==='running'?3_000:20_000)
  const info=object(report.value?.job)
  const valid=info.id===id&&sameSubject(job,info)
  const baseline=text(info.baseline)
  const listed=jobs.find(row=>row.id===baseline)
  // A baseline may be older than the 30 recent jobs in /validation. Only follow
  // the server's own link and verify its subject and evidence before comparing.
  const candidate=valid&&validId(baseline)&&baseline!==id&&(!listed||sameSubject(info,listed))
  const previous=useRead(candidate?root+'/evaluations/'+segment(baseline):undefined)
  const prior=object(previous.value?.job)
  const baselineValid=candidate&&!previous.error&&prior.id===baseline&&sameSubject(info,prior)
  const stages=rows(report.value?.stages)
  const old=rows(previous.value?.stages)
  if(report.error&&!report.value)return <Problem error={report.error} reload={report.reload}/>
  if(report.loading)return <p role="status">正在读取评测记录…</p>
  if(!report.value||!Array.isArray(report.value.stages))return <Problem error="评测明细格式不完整。" reload={report.reload}/>
  if(!valid)return <Problem error="评测记录与所选任务不一致。" reload={report.reload}/>
  const issue=text(report.value.error)||text(info.error)
  return <>
    <div className="fe-meta">
      <h3>{title(info)}</h3><b>{caption(info.status)}</b>
    </div>
    {report.error&&<Problem error={'保留上次读取的评测。'+report.error} reload={report.reload}/>}
    <div className="fe-line"><span>{date(info.created_at)}</span><span>{duration(info.duration)}</span><span>{id}</span></div>
    {issue&&<p role="alert">{issue}</p>}
    {text(report.value.blocked_at)&&<p>受阻环节　{caption(report.value.blocked_at)}</p>}
    {baseline&&(previous.error?<Problem error={'基准读取失败。'+previous.error} reload={previous.reload}/>:
      previous.loading&&candidate?<p role="status">正在核对基准…</p>:baselineValid?
      <p className="fe-line">服务端基准　{date(prior.created_at)}　{baseline}</p>:
      <p role="status">无法确认同条件基准，暂不显示对比。{previous.error}</p>)}
    {!stages.length&&<p>{info.status==='running'?'当前阶段　'+(caption(info.stage)||'运行中'):'本次没有评测明细。'}</p>}
    {stages.map((stage,i)=>{
      const compared=baselineValid&&old.some(item=>stageMatches(stage,item))
      const comparison=object(stage.comparison)
      const result=compared&&text(comparison.status)
      const scope=stage.scope==='offline_runner_validation'?'离线执行验证':
        stage.scope==='worker_evaluation'?'Worker 评测':text(stage.scope)
      return <section key={i} className="fe-stage">
        <div className="fe-meta"><h4>{stage.kind==='team'?'团队联合验证':text(stage.name)}</h4>
          <small>{[scope,text(stage.model)].filter(Boolean).join(' · ')}</small></div>
        {result?<p className="fe-change">与基准相比　{caption(result)}</p>:
          baselineValid&&<p className="fe-line">此阶段无同条件比较结论。</p>}
        {rows(stage.attempts).map((item,j)=><Attempt key={j} item={item} compared={!!result} path={path+'/files/'+i+'/'+j}/>)}
      </section>
    })}
  </>
}

export function Evaluations({workflow}:{workflow:HostWorkflow}) {
  return <History key={workflow.id} workflow={workflow}/>
}
function History({workflow}:{workflow:HostWorkflow}) {
  const [selected,choose]=useState('')
  const [query,search]=useState('')
  const root='/workflows/'+segment(workflow.id)
  // New servers can read history without initialising plugins or MCP tools.
  const isolated=workflow.raw.evaluationHistory===true
  const state=useRead(root+(isolated?'/evaluations':'/validation'),isolated)
  const jobs=rows(state.value?.jobs).filter(row=>row.workflow===workflow.id&&validId(row.id))
  const terms=query.toLowerCase().trim().split(/\s+/)
  const filtered=jobs.filter(job=>terms.every(t=>[text(job.id),title(job),caption(job.status)].join(' ').toLowerCase().includes(t)))
  const current=filtered.find(row=>row.id===selected)??filtered[0]
  return <section className="fe-page" aria-label="工作流评测记录">
    {state.value&&<header><label className="mod-search"><Search size={15}/><input type="search" aria-label="查找评测" value={query}
      onChange={e=>search(e.target.value)} placeholder="查找 Worker、案例或编号"/></label>
      {isolated&&<StartEvaluation root={root} workflow={workflow.id} jobs={jobs}
        done={id=>{choose(id);search('');void state.reload()}}/>}
    </header>}
    {!state.value&&!isolated&&<div className="fe-consent">
      <p>读取评测目录时，服务可能初始化插件和 MCP 工具。不会发起新的评测。</p>
      {!state.error&&!state.loading&&<button className="mod-button" onClick={state.reload}>读取评测记录</button>}
    </div>}
    {state.error&&<Problem error={state.error} reload={state.reload}/>}
    {state.loading?<p role="status">正在读取评测…</p>:
      !state.value?null:<>
      {text(state.value.package_problem)&&<p>整包验证不可用　{text(state.value.package_problem)}</p>}
      {!Array.isArray(state.value.jobs)?<Problem error="评测记录格式不完整。" reload={state.reload}/>:
        !current?<p className="mod-empty">{jobs.length?'没有匹配的评测':'这个工作流还没有评测记录。'}</p>:
        <div className="fe-body">
          <div className="fe-rows" aria-label="评测列表">
            {filtered.map(job=><button key={text(job.id)} className="mod-row" aria-pressed={current===job}
              onClick={()=>choose(text(job.id))} title={title(job)+' · '+text(job.id)}
              onContextMenu={e=>menuFor(e,[
                {label:'查看评测',icon:Check,action:()=>choose(text(job.id))},
                {label:'复制评测编号',icon:Copy,action:()=>copyText(text(job.id))},
              ])}>
              <span className="mod-row-copy"><b className="truncate">{title(job)}</b><small className="truncate">{date(job.created_at)}</small></span>
              <small>{caption(job.status)}</small>
            </button>)}
          </div>
          <div className="fe-detail" key={text(current.id)}>
            <Report jobs={jobs} root={root} job={current}/>
          </div>
        </div>}
    </>}
  </section>
}
