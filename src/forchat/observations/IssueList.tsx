import {useState} from 'react'
import {segment} from '../api'
import {DisclosureSummary} from '../Disclosure'
import {timeLabel} from '../graph/projection'
import {useRecordSync} from '../records/useRecordSync'
import type {Assignment} from './records'

type Event={traceIndex:number;ts:number;delivery?:number;tool:string;tool_execution?:string;action_result?:string
  arguments?:unknown;result?:string;reason?:string;detail?:string;exitCode?:number}
type Props={run:string;worker:Assignment;actions:Record<string,string>;outcomes:Record<string,string>}
const options=[['all','全部'],['fault','执行失败'],['test','检查与命令'],['refused','参数与拒绝']] as const
function kind(row:Event){
  return row.tool_execution==='failed'?'fault':row.tool_execution==='ok'?'test':'refused'
}

export function IssueList({worker:w,run,actions,outcomes}:Props){
  const [open,expand]=useState(false)
  const [filter,choose]=useState('all')
  const path='/runs/'+segment(run)+'/workers/'+segment(w.id)+'/history?view=trace&issues=1'
  const read=useRecordSync({path,active:open,waitMs:0,refreshKey:String(w.issues.at(-1)?.at),
    parse:data=>(data as {events:Event[]}).events})
  const rows=read.value?.filter(e=>filter==='all'||kind(e)===filter).reverse()
  return <details className="obs-block obs-issues" onToggle={e=>expand(e.currentTarget.open)}>
    <DisclosureSummary>查看异常和未通过项</DisclosureSummary>
    <div className="switcher" role="group" aria-label="筛选工具记录">
      {options.map(([id,title])=><button key={id} aria-pressed={filter===id} onClick={()=>choose(id)}>{title}</button>)}
    </div>
    {read.error&&<p role="alert">{read.error}</p>}
    {read.loading&&<p className="obs-caption">正在读取调用回执…</p>}
    {rows?.length===0&&<p className="obs-caption">此分类暂无记录。</p>}
    {rows?.map(row=><details key={row.traceIndex}>
      <DisclosureSummary>
        <small>{timeLabel(row.ts)} · 第 {row.delivery??1} 轮</small><b>{row.tool}</b>
        <div className="spacer"/><span>{row.tool_execution==='ok'?actions[row.action_result??'']||row.action_result:
          outcomes[row.tool_execution??'denied']||row.tool_execution}</span>
      </DisclosureSummary>
      <div className="obs-inset">
        {row.arguments!=null&&<pre>{typeof row.arguments==='string'?row.arguments:JSON.stringify(row.arguments,null,2)}</pre>}
        {row.exitCode!=null&&<small>退出码 {row.exitCode}</small>}
        <pre>{row.result||row.detail||row.reason||'无详细输出'}</pre>
      </div>
    </details>)}
    {rows&&<p className="obs-caption">按事件时间倒序展示调用和回执摘要，长文本可能已截短。</p>}
  </details>
}
