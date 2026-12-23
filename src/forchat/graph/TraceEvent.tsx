import {useState} from 'react'
import {DisclosureSummary} from '../Disclosure'
import {segment} from '../api'
import {MessageText,CodeBlock} from '../chat/MessageText'
import {useRecordSync} from '../records/useRecordSync'
import type {Raw} from '../types'
import {eventName,string,timeLabel} from './projection'

type Trace={event:Raw;fullTool:boolean;source:{file:string;line:number}}
function loadTrace(data:unknown,item:Raw){
  const result=data as Trace
  const record=result?.event
  if(!record||record.worker_id!==item.worker_id||record.ts!==item.ts||record.type!==item.type||
    (record.delivery!=null&&record.delivery!==item.delivery)||(item.tool&&record.tool!==item.tool))
    throw Error('原始记录与当前实例或轮次不一致。')
  return result
}

function Parameters({trace}:{trace:Trace}){
  const value=trace.event.arguments
  if(value==null)return <small>该次调用没有记录参数。</small>
  if(typeof value==='string'||!value||typeof value!=='object'||Array.isArray(value))
    return <CodeBlock language={trace.fullTool?'参数':'参数摘要'} code={String(value)}/>
  const fields=Object.entries(value)
  if(!fields.length)return <small>无参数</small>
  return <dl className="fc-event-params">{fields.map(([key,arg])=>{
    const text=typeof arg==='string'?arg:JSON.stringify(arg,null,2)
    const code=key==='command'||['content','old_string','new_string','code','script'].includes(key)
    return <div key={key}><dt>{key}</dt><dd>
      {code||typeof arg!=='string'?<CodeBlock code={text} language={typeof arg!=='string'?'json':key==='command'?'shell':''}/>:
        <MessageText text={text}/>}
    </dd></div>
  })}</dl>
}

function Report({value}:{value:Raw}){
  const groups=['evidence','artifacts','unresolved'] as const
  const labels={evidence:'验收证据',artifacts:'交付文件',unresolved:'未解决'}
  return <>
    {string(value.summary)&&<MessageText text={string(value.summary)}/>}
    {groups.map(key=>{
      const list=value[key]
      if(!Array.isArray(list)||!list.length)return null
      return <section className="fc-report-list" key={key}><h4>{labels[key]}</h4>
        {list.map((item,i)=><MessageText key={i} text={typeof item==='string'?item:JSON.stringify(item)}/>)}
      </section>
    })}
    <details><DisclosureSummary>完整报告字段</DisclosureSummary>
      <CodeBlock code={JSON.stringify(value,null,2)} language="json"/></details>
  </>
}

export function TraceEvent({item,run}:{item:Raw;run:string}){
  const [open,set]=useState(false)
  const tool=item.type==='tool_call'
  const wid=string(item.worker_id)
  const source=typeof item.traceIndex==='number'&&Number.isSafeInteger(item.traceIndex)&&item.traceIndex>=0&&!!wid
  const detail=useRecordSync({path:source?'/runs/'+segment(run)+'/workers/'+segment(wid)+'/history?view=trace&index='+item.traceIndex:'',
    active:!!source&&open,waitMs:0,parse:data=>loadTrace(data,item)})
  const report=detail.value?.event.report
  return <details className="fc-trace-detail" open={open} onToggle={e=>set(e.currentTarget.open)}>
    <DisclosureSummary>
      <time>{timeLabel(item.ts)}</time><b>{eventName(item)}</b>
      <span className="fc-event-tag truncate">{tool?string(item.tool)||string(item.detail):string(item.verdict)}</span>
      {typeof item.delivery==='number'&&<small>第 {item.delivery} 轮</small>}
    </DisclosureSummary>
    {open&&<div className="fc-trace-source">
      {detail.error&&<p role="alert">{detail.error}</p>}
      {source&&detail.loading&&<small>正在读取原记录…</small>}
      {tool?(detail.value?<Parameters trace={detail.value}/>:!source&&<small>此记录没有可核对的参数索引。</small>):
        report&&typeof report==='object'?<Report value={report as Raw}/>:<MessageText text={string(item.detail)}/>}
      {detail.value?.source&&<small>{detail.value.source.file} · 第 {detail.value.source.line} 行</small>}
    </div>}
  </details>
}
