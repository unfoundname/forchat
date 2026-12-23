import {DisclosureSummary} from '../Disclosure'
import {useMemo,useState} from 'react'
import {ChevronDown,Copy,Search} from 'lucide-react'
import {Menu} from '../../shared/ui'
import {copyText,menuFor} from '../../shared/context'
import {segment} from '../api'
import type {HostWorkflow,Raw} from '../types'
import {display,object,text,version} from './model'
import {useRead} from './read'
import {Problem} from './WorkerDetails'

type Change={field:string;before:unknown;after:unknown}
function diff(before:unknown,after:unknown,path:string[],rows:Change[]) {
  if(before===after)return
  const a=object(before),b=object(after)
  if(a&&b) {
    for(const key of new Set([...Object.keys(a),...Object.keys(b)])) {
      diff(Object.hasOwn(a,key)?a[key]:undefined,Object.hasOwn(b,key)?b[key]:undefined,[...path,key],rows)
    }
    return
  }
  if(JSON.stringify(before)!==JSON.stringify(after))rows.push({field:path.join(' / '),before,after})
}
const caption=(w:HostWorkflow)=>[w.name,version(w.raw),w.id].filter(Boolean).join(' · ')

function Definitions({prior,current}:{prior:HostWorkflow;current:HostWorkflow}) {
  const left=useRead('/workflows/'+segment(prior.id)+'/definition')
  const right=useRead('/workflows/'+segment(current.id)+'/definition')
  const [query,search]=useState('')
  const changes=useMemo(()=>{
    const rows:Change[]=[]
    if(left.value&&right.value)diff(left.value,right.value,[],rows)
    return rows
  },[left.value,right.value])
  const failure=left.error||right.error
  const retry=()=>{left.reload();right.reload()}
  if(failure&&(!left.value||!right.value))return <Problem error={failure} reload={retry}/>
  if(left.loading||right.loading)return <p role="status" className="mod-empty">正在读取两个定义…</p>
  if(!object(left.value?.workers)||!object(right.value?.workers))
    return <Problem error="缺少完整 Worker 定义，无法进行比较。" reload={()=>{left.reload();right.reload()}}/>
  const filtered=changes.filter(c=>[c.field,display(c.before),display(c.after)].join(' ').toLowerCase().includes(query.toLowerCase().trim()))
  return <section className="fc-wf-diff" aria-label="生效定义差异">
    {failure&&<Problem error={'保留上次读取的定义。'+failure} reload={retry}/>}
    <div className="fc-wf-diff-tools">
      <label className="mod-search"><Search size={15}/><input type="search" placeholder="字段、节点或内容" aria-label="搜索定义差异" value={query} onChange={e=>search(e.target.value)}/></label>
      <small className="mod-muted">{filtered.length} 项差异</small>
    </div>
    <p className="mod-muted">按这两份已安装定义逐项核对。版本沿革与验收结果以服务端记录为准。</p>
    {filtered.length===0&&<p className="mod-empty">{changes.length?'没有匹配的差异':'两份生效定义一致'}</p>}
    {filtered.map(({field,before,after},index)=><article key={field+'-'+index}>
      <h3>{field}</h3>
      <div className="fc-wf-pair">{[prior,current].map((v,i)=>{
        const content=display(i?after:before)
        return <div key={v.id} onContextMenu={e=>menuFor(e,[{label:'复制此项内容',icon:Copy,action:()=>copyText(content)}])}>
          <small className="mod-muted">{caption(v)}</small>
          <pre>{content}</pre></div>
      })}</div>
    </article>)}
  </section>
}

export function DefinitionDiff({workflow,workflows}:{workflow:HostWorkflow;workflows:HostWorkflow[]}) {
  const catalog=useRead('/workflows')
  const history=useRead(workflow.raw.revisionHistory===true?'/workflows/'+segment(workflow.id)+'/history':undefined)
  const lineage=(Array.isArray(history.value?.revisions)?history.value.revisions:[])
    .flatMap(item=>{const row=object(item);return row&&text(row.id)?[row]:[]})
  const current=lineage.find(item=>item.id===workflow.id)
  const rows=Array.isArray(catalog.value?.workflows)?catalog.value.workflows:[]
  const registry=rows.map(object).find(item=>item?.id===workflow.id)
  const source:Raw={...workflow.raw,...registry,...current}
  const [choice,choose]=useState<string>()
  // A catalog may expose explicit change metadata. Never infer ancestry
  // from the name, installation order, or a coincident version number.
  const id=choice??text(source.baseId)
  const options=workflows.filter(item=>item.id!==workflow.id)
  const prior=options.find(item=>item.id===id)
  const serverDiff=text(source.diff)
  return <div className="fc-wf-list mod-body" role="region" aria-label="工作流版本比较">
    {catalog.error&&<Problem error={catalog.error} reload={catalog.reload}/>}
    {history.error&&<Problem error={history.error} reload={history.reload}/>}
    {text(history.value?.warning)&&<p className="mod-muted">{text(history.value?.warning)}</p>}
    <div className="fc-wf-catalog">
      <div><h3>{workflow.name}</h3><span className="mod-muted">{workflow.id}　{version(workflow.raw)}</span></div>
      {text(source.baseId)&&<span>来源工作流　{text(source.baseId)}</span>}
      {text(source.baseDigest)&&<span>定义摘要　{text(source.baseDigest)}</span>}
      {text(source.validation)&&<span>保存时　{source.validation==='configuration-passed'&&source.evaluation==='pending'?
        '配置已验证 · 尚未评测':text(source.validation)}</span>}
      {lineage.length>1&&<details><DisclosureSummary>历史修订 · {lineage.length}</DisclosureSummary>
        {lineage.map(item=><section className="fc-wf-field" key={text(item.id)}>
          <button className="mod-button" disabled={!options.some(w=>w.id===item.id)}
            onClick={()=>choose(text(item.id))}>{version(item)} · {text(item.name)||text(item.id)}</button>
          {text(item.node)&&<small>　{ text(item.node) }</small>}
          {item!==current&&text(item.diff)&&<pre>{text(item.diff)}</pre>}
        </section>)}
      </details>}
    </div>
    {serverDiff&&<details open><DisclosureSummary>服务端变更记录</DisclosureSummary><pre>{serverDiff}</pre></details>}
    {options.length?<div className="fc-wf-compare-choice">
      <span className="mod-muted">对照定义</span>
      <Menu label="选择对照定义" filterLabel="搜索工作流" align="left" className="mod-button"
        choices={options.map(item=>({key:item.id,label:caption(item),selected:item.id===id,action:()=>choose(item.id)}))}>
        <span className="truncate">{prior?caption(prior):'选择已安装工作流'}</span><ChevronDown size={14}/>
      </Menu>
    </div>:<p className="mod-empty">暂无其他可对照的工作流定义</p>}
    {prior&&<Definitions key={prior.id} prior={prior} current={workflow}/>}
    {!prior&&!serverDiff&&!catalog.loading&&!history.loading&&<p className="mod-muted">当前目录未提供可回看的修订记录。</p>}
  </div>
}
