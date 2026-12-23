import {DisclosureSummary} from '../Disclosure'
import {useState} from 'react'
import { ChevronRight, Copy, Search, X } from 'lucide-react'
import { IconButton } from '../../shared/ui'
import { Glyph } from '../../shared/Glyph'
import { menuFor,copyText } from '../../shared/context'
import type {Definition} from '../../studio/types'
import {segment} from '../api'
import type {HostWorkflow,Raw} from '../types'
import {display,object,strings,text} from './model'
import {useRead} from './read'
import {Revision} from './Revision'
import {Ability,CompareWorkers} from '../observations/Ability'
import type {Performance} from '../observations/records'

type History={value?:Performance;error:string;loading:boolean}

export function Problem({error,reload}:{error:string;reload:()=>void}) {
  return <div className="fc-wf-problem" role="alert"><span>{error}</span>
    <button className="mod-button" onClick={reload}>重试</button>
  </div>
}

function Field({title,value}:{title:string;value:unknown}) {
  if(value===undefined||value===null||value==='')return null
  const label=display(value)
  return <section className="fc-wf-field" onContextMenu={e=>menuFor(e,[
    {label:'复制'+title,icon:Copy,action:()=>copyText(label)},
  ])}><h4>{title}</h4><p>{label}</p></section>
}
function RawFields({label,info}:{label:string;info:unknown}) {
  if(!info)return null
  return <details><DisclosureSummary>{label}</DisclosureSummary><pre>{display(info)}</pre></details>
}
function Effective({data}:{data:Raw}) {
  const spec=object(data.effective)
  if(!spec)return <p className="wf-copy">服务未提供生效配置。</p>
  const tools=strings(data.modelTools ?? spec.tools)
  const mcp=tools.filter(t=>t.startsWith('mcp__'))
  const docs=object(data.skillDocuments)
  return <>
    <Field title="提示词" value={spec.role}/>
    <Field title="模型" value={spec.model}/>
    <Field title="可派发" value={spec.can_spawn}/>
    <Field title="Skills" value={spec.skills}/>
    {docs&&Object.entries(docs).map(([name,doc])=><RawFields key={name} label={name} info={object(doc)?.body}/>)}
    <Field title="Tools" value={spec.tools===undefined?undefined:tools.filter(t=>!t.startsWith('mcp__'))}/>
    <Field title="MCP" value={mcp.length?mcp:undefined}/>
    <Field title="Hooks" value={spec.hooks}/>
    <Field title="预算" value={spec.budget}/>
    <Field title="上下文长度" value={spec.context_tokens}/>
    <Field title="定义摘要" value={data.baseDigest}/>
    <RawFields label="节点原始声明" info={data.raw}/>
    <RawFields label="继承的模板" info={data.inherited}/>
    <RawFields label="完整生效配置" info={data.effective}/>
  </>
}

export function WorkerDetails({workflow,worker,close,open,history,openRun}:{
  history?:History;openRun?:(id:string)=>void
  workflow:HostWorkflow;worker:Definition;close:()=>void;open:(id:string)=>void
}) {
  const detail=useRead('/workflows/'+segment(workflow.id)+'/nodes/'+segment(worker.id))
  const mismatch=detail.value&&(detail.value.name!==worker.id||
    (detail.value.version!=null&&workflow.raw.version!=null&&String(detail.value.version)!==String(workflow.raw.version)))
  return <section className="mod-side fc-wf-inspector">
    <header className="mod-title"><h2>Worker 详情</h2><span className="spacer"/>
      <IconButton icon={X} label="关闭 Worker 详情" onClick={close}/>
    </header>
    <div className="mod-scroll">
      <div className="wf-worker"><Glyph glyph={worker.glyph}/><div><h3>{worker.name}</h3>
        <span className="mod-muted">{worker.group?'引用 '+worker.group:workflow.name}</span></div></div>
      {worker.description&&<p className="wf-copy">{worker.description}</p>}
      {history&&<Ability profile={history.value?.templates[worker.id]} pending={history.loading||!!history.value?.indexing} openRun={openRun}/>}
      {detail.loading&&<p role="status">正在读取配置…</p>}
      {(detail.error||mismatch)&&<Problem error={detail.error||'节点或版本已变化。'} reload={detail.reload}/>}
      {detail.value&&!mismatch&&<>
        <Revision workflow={workflow} node={worker.id} detail={detail.value} open={open}/>
        <Effective data={detail.value}/>
      </>}
    </div>
  </section>
}

export function WorkerLibrary({workers,selected,choose,history}:{history?:History;workers:Definition[];selected?:string;choose:(id:string)=>void}) {
  const [query,search]=useState('')
  const [view,mode]=useState<'templates'|'reuse'|'performance'>('templates')
  const library=view==='reuse'
  const shared=useRead(library?'/workflows/reusable-workers':undefined)
  const match=(parts:string[])=>parts.join(' ').toLowerCase().includes(query.toLowerCase().trim())
  const results=workers.filter(w=>match([w.name,w.group,w.description,...w.tools,...w.skills]))
  const reusable=(Array.isArray(shared.value?.workers)?shared.value.workers:[]).flatMap(item=>{
    const row=object(item)
    return row&&text(row.name)&&match([text(row.name),text(row.description)])?[row]:[]
  })
  return <>
    <div className="mod-rail fc-wf-rail">
      <label className="mod-search" data-no-context><Search size={16}/><input type="search" aria-label="搜索 Worker" placeholder="搜索名称、工具或技能"
        value={query} onChange={e=>search(e.target.value)}/></label>
      <div className="switcher"><button aria-pressed={view==='templates'} onClick={()=>mode('templates')}>工作流内</button>
        <button aria-pressed={library} onClick={()=>mode('reuse')}>可复用</button>
        {history&&<button aria-pressed={view==='performance'} onClick={()=>mode('performance')}>能力评价</button>}</div>
    </div>
    {history?.error&&<p role="alert" className="mod-muted">{history.error}</p>}
    {history?.value?.indexing&&<p className="mod-muted" role="status">正在索引历史，当前仅显示已核对的样本。</p>}
    {!!history?.value?.errors&&<p className="mod-muted">部分历史暂时无法读取。</p>}
    {view==='performance'&&history?<CompareWorkers workers={results} choose={choose} selected={selected}
      profiles={history.value?.templates??{}} loading={history.loading||!!history.value?.indexing}/>:<div className="mod-body fc-wf-list">
      {!library&&results.map(worker=><button key={worker.id} className="mod-row" aria-pressed={selected===worker.id}
        onClick={()=>choose(worker.id)} onContextMenu={e=>menuFor(e,[
          {label:'查看节点配置',icon:ChevronRight,action:()=>choose(worker.id)},
          {label:'复制 Worker 名称',icon:Copy,action:()=>copyText(worker.name)},
        ])}><Glyph glyph={worker.glyph}/><span className="mod-row-copy">
          <b className="truncate">{worker.name}</b><small className="truncate">{worker.description||worker.group}</small></span>
        {worker.group&&<small className="mod-muted truncate">引用 {worker.group}</small>}<ChevronRight size={15}/>
      </button>)}
      {library&&reusable.map(row=>{
        const owners=workers.filter(w=>w.group===row.name)
        return <details key={text(row.name)}><DisclosureSummary>{text(row.name)} · {strings(row.cases).length} 个案例</DisclosureSummary>
          <p>{text(row.description)}</p>
          <p>评测案例　{strings(row.cases).join('、')||'无'}</p>
          {owners.map(w=><button key={w.id} className="mod-button" onClick={()=>choose(w.id)}>当前引用　{w.name}<ChevronRight size={14}/></button>)}
        </details>
      })}
      {library&&shared.loading?<p role="status">正在读取可复用 Worker…</p>:
        library&&shared.error?<Problem error={shared.error} reload={shared.reload}/>:
        !(library?reusable:results).length?<p className="mod-empty">没有匹配的 Worker</p>:null}
    </div>}
  </>
}
