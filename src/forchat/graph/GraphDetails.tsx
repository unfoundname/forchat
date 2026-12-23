import {MessageText} from '../chat/MessageText'
import {ReferenceRun} from '../records/ProjectLinks'
import {TraceEvent} from './TraceEvent'
import {CheckResults} from './CheckResults'
import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Copy, X } from 'lucide-react'
import { IconButton, Menu } from '../../shared/ui'
import { copyText, menuFor } from '../../shared/context'
import type { Raw } from '../types'
import {controlLabel,type WorkerTerminal} from '../development/workspace'
import { errorText, get, segment } from '../api'
import { eventName,eventDescription,timeLabel,string,statusName,type Projection,type Instance } from './projection'
import { AcceptanceDetails } from './AcceptanceDetails'
import { DisclosureMark,DisclosureSummary } from '../Disclosure'
import {object,strings} from '../workflows/model'

type Props={
  projection:Projection;timeline:Raw[];worker?:Instance;inspect:(id:string)=>void;close:()=>void
  replacements:Map<string,string>
  round?:number;choose:(value?:number)=>void
  control?:WorkerTerminal['control']
}

// A graph node contains only the first 120 characters of the task. Fetch the
// server's full task on demand and check the delivery before displaying it.
function Original({runId,id,delivery,at}:{runId:string;id:string;delivery:number;at?:number}) {
  const [open,toggle]=useState(false)
  const [value,setValue]=useState<{task?:string;error?:string}>()
  useEffect(()=>{
    if(!open)return
    const controller=new AbortController()
    const {signal}=controller
    async function load(){
      try {
        const url='/runs/'+segment(runId)+'/workers/'+segment(id)+'/history?view=task'
        const data=await get(url+(at===undefined?'':'&at='+encodeURIComponent(String(at))),signal)
        if(data.delivery!==delivery)throw Error('交付轮次已变化，请在最新记录中重新选择。')
        if(typeof data.task!=='string')throw Error('本轮没有可用的下发原文。')
        if(!signal.aborted)setValue({task:data.task})
      }catch(e){if(!signal.aborted)setValue({error:errorText(e)})}
    }
    void load()
    return ()=>controller.abort()
  },[open,runId,id,delivery,at])
  return <div className="live-original">
    <button className="live-link" aria-expanded={open} onClick={()=>{setValue(undefined);toggle(!open)}}>
      {open?'收起下发原文':'查看下发原文'}<DisclosureMark/>
    </button>
    {open&&<div className="live-source">
      {!value?<small role="status">正在读取下发原文…</small>:value.error?<small role="alert">{value.error}</small>:<>
        <div>第 {delivery} 轮<IconButton icon={Copy} size={13} label="复制下发原文" onClick={()=>copyText(value.task!)}/></div>
        <section onContextMenu={e=>menuFor(e,[{label:'复制下发原文',icon:Copy,action:()=>copyText(value.task!)}])}>
          <MessageText text={value.task??''}/>
        </section>
      </>}
    </div>}
  </div>
}

export function GraphDetails({projection,timeline,worker,inspect,close,replacements,round,choose,control}:Props) {
  const [limit,setLimit]=useState(40)
  const {tree}=projection
  const all=useMemo(()=>timeline.filter(e=>!worker||e.worker_id===worker.id),[timeline,worker?.id])
  const rounds=useMemo(()=>{
    const ids=new Set<number>()
    if(worker?.delivery)ids.add(worker.delivery)
    for(const point of all)if(typeof point.delivery==='number')ids.add(point.delivery)
    return [...ids].sort((a,b)=>b-a)
  },[all,worker?.delivery])
  const visible=round&&rounds.includes(round)?round:undefined
  const events=useMemo(()=>visible?all.filter(e=>e.delivery===visible):all,[all,visible])
  const label=(id:string)=>tree.labels.get(id)??tree.byId.get(id)?.name??id
  const newer=worker&&replacements.get(worker.id)
  const older=worker&&[...replacements].find(([,value])=>worker.id===value)?.[0]
  const jump=(id:string,title:string)=><button className="live-jump" disabled={!tree.byId.has(id)} title={id}
    onClick={()=>inspect(id)}><span>{title}</span><b className="truncate">{label(id)}</b><ChevronRight size={13}/></button>
  const usage=worker?.raw.tokens
  const delivery=visible??worker?.delivery
  const past=visible&&visible!==worker?.delivery
  const scope=past?undefined:object(worker?.raw.executionScope)
  const at=past?events.at(-1)?.ts:undefined
  return <section className="live-details" aria-label={worker?'实例详情':'运行时间线'}>
    <header>
      {worker?<><strong className="truncate">{label(worker.id)}</strong>
        <small>{!past&&(control==='operator'||control==='requested')?controlLabel[control]:statusName(worker.status)}</small></>:<strong>运行时间线</strong>}
      <IconButton label="关闭运行详情" icon={X} onClick={close} size={15}/>
    </header>
    <ReferenceRun.Provider value={projection.runId}>
    <div className="live-records" data-scroll>
      {worker&&<div className="live-instance">
        <dl className="fc-instance-meta">
          <div><dt>实例</dt><dd>{worker.id}<IconButton icon={Copy} size={13} label="复制实例编号" onClick={()=>copyText(worker.id)}/></dd></div>
          <div><dt>模板</dt><dd>{worker.template}</dd></div>
          {delivery&&<div><dt>交付</dt><dd>{past?'历史':'当前'}第 {delivery} 轮</dd></div>}
          {typeof usage==='number'&&usage>0&&<div><dt>累计 Token</dt><dd>{usage.toLocaleString()}</dd></div>}
          {string(worker.raw.modelChoice)&&<div data-model><dt>模型</dt><dd>{string(worker.raw.modelChoice)}</dd></div>}
          {scope&&string(scope.loop)&&<div data-model><dt>执行循环</dt><dd>{string(scope.loop)}</dd></div>}
          {worker.raw.workKind==='inspection'&&<div><dt>子需求</dt><dd>检验</dd></div>}
        </dl>
        {scope&&<details className="fc-scope-view" key={string(scope.id)}>
          <DisclosureSummary><span>执行范围</span>
            {typeof scope.released==='boolean'&&<small>{scope.released?'已释放':'清理失败'}</small>}
          </DisclosureSummary>
          <dl>
            {string(scope.terminal)&&<div><dt>终端</dt><dd>{string(scope.terminal)}</dd></div>}
            {string(scope.compression)&&<div><dt>上下文压缩</dt><dd>{string(scope.compression)}</dd></div>}
            {Array.isArray(scope.pipeline)&&<div><dt>工具管线</dt><dd>{strings(scope.pipeline).join(' → ')||'未添加插件'}</dd></div>}
            {Array.isArray(scope.tools)&&<div><dt>可用工具</dt><dd className="fc-scope-tools">{strings(scope.tools).map(name=>
              <code key={name}>{name}</code>)}</dd></div>}
          </dl>
        </details>}
        {!past&&<>
          <MessageText text={worker.task||worker.template}/>
          {worker.action&&worker.action!==worker.raw.current_tool&&worker.action!==worker.summary&&<MessageText text={worker.action}/>}
          {worker.summary&&<MessageText text={worker.summary}/>}
          {string(worker.raw.current_tool)&&<small>正在调用 {string(worker.raw.current_tool)}</small>}
        </>}
        {past&&<small>正在查看第 {visible} 轮记录，切回当前轮次后可操作实例。</small>}
        {delivery&&(!past||typeof at==='number')&&<Original key={delivery+'-'+(past?String(at):'current')} runId={projection.runId}
          id={worker.id} delivery={delivery} at={typeof at==='number'?at:undefined}/>}
        {!past&&<AcceptanceDetails worker={worker}/>}
        {worker.parent&&jump(worker.parent,'派发者')}
        {older&&jump(older,'原实例')}
        {newer&&jump(newer,'替换实例')}
      </div>}
      <div className="live-event-bar">
        <b>事件 {events.length}</b>
        {worker&&rounds.length>1&&<Menu label="交付轮次" choices={[{label:'全部轮次',selected:!visible,action:()=>choose(undefined)},
          ...rounds.map(n=>({label:'第 '+n+' 轮',selected:n===visible,action:()=>choose(n)}))]}>
          {visible?'第 '+visible+' 轮':'全部轮次'}<ChevronDown size={13}/>
        </Menu>}
      </div>
      <ol>
        {events.slice(-limit).reverse().map((item,i)=>{
          const id=string(item.worker_id)
          const checks=item.type==='checks_result'&&Array.isArray(item.items)?
            item.items.filter((row):row is Raw=>!!row&&typeof row==='object'&&!!string(row.name)):[]
          const body=eventDescription(item,checks)
          const title=eventName(item)
          const when=timeLabel(item.ts)
          const detail=typeof item.delivery==='number'?'第 '+item.delivery+' 轮':''
          return <li key={events.length-i} data-event={string(item.type)} data-delivery={item.delivery as number|undefined}
            onContextMenu={e=>menuFor(e,[{label:'复制事件内容',icon:Copy,action:()=>copyText([when,id,title,detail,eventDescription(item)].filter(Boolean).join(' · '))}])}>
            {item.type==='tool_call'||item.type==='report'?<TraceEvent run={projection.runId} item={item}/>:<>
              <div className="fc-event-meta"><time>{when}</time><b>{title}</b>
                {checks.length>0&&<span className="fc-event-tag truncate" title={checks.map(c=>string(c.name)).join('、')}>
                  {checks.length===1?string(checks[0].name):checks.length+' 项'}</span>}<small>{detail}</small></div>
              {body&&<MessageText text={body}/>}
              <CheckResults checks={checks}/>
            </>}
            {!worker&&id&&jump(id,'实例')}
          </li>
        })}
      </ol>
      {!events.length&&<p className="live-info">服务尚未返回事件。</p>}
      {limit<events.length&&<button className="live-link" onClick={()=>setLimit(n=>n+40)}>更早的事件</button>}
    </div>
    </ReferenceRun.Provider>
  </section>
}
