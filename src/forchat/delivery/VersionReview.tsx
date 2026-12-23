import {useRef,useState} from 'react'
import {ArrowLeft,Check,ChevronDown,ChevronLeft,ChevronRight,Columns2,Copy,FileCheck2,GitBranch,ListFilter,MessageSquare,Network,Search} from 'lucide-react'
import {copyText,menuFor} from '../../shared/context'
import {IconButton} from '../../shared/ui'
import type {DeliveryProps,Raw} from '../types'
import {useVersions} from './useVersions'
import {isAccepted,records,string,type Version,checkLabels,compareVersions} from './versions'
import {versionResource} from './resource'
import {ResourceRow} from './ResourceRow'

const caption=(v:Version)=>isAccepted(v)?'V'+v.versionNumber:v.title
function VersionResource({item,artifact,openFile,project}:{item:Version;artifact:Raw}&Pick<DeliveryProps,'openFile'|'project'>) {
  const file=versionResource(project.id,item.identity,{name:string(artifact.name),path:string(artifact.path),
    sha256:artifact.sha256==null?undefined:string(artifact.sha256),url:string(artifact.url)})
  return file?<ResourceRow item={file} openFile={resource=>{
    const linked={...resource,runId:item.runId}
    openFile(linked)
  }}/>:<p className="fd-hint">
    {string(artifact.name)||'版本文件'}　地址或摘要不可用</p>
}
function VersionActions({item,project,openRun,feedback}:DeliveryProps&{item:Version}) {
  const source=project.runs.find(r=>r.id===item.runId)
  if(!source)return null
  return <div className="fd-actions">
    <button className="fd-action" onClick={()=>openRun(source.id,'graph')}><Network size={14}/>运行拓扑</button>
    {item.canPreview&&<button className="fd-action" onClick={()=>openRun(source.id,'delivery')}>查看交付与预览</button>}
    <button className="fd-action" onClick={()=>feedback(source.id,caption(item)+' · '+source.title)}><MessageSquare size={14}/>提出修改</button>
  </div>
}
function VersionDetail({item,...props}:DeliveryProps&{item:Version}) {
  const accepted=isAccepted(item)
  const checks=records(item.report?.checks)
  return <div className="fd-version-detail">
    <small>{accepted?'运行编号':'提交'}　{item.identity}</small>
    {accepted&&<>
      {item.parentRunId&&<small>起始版本　{item.parentRunId}</small>}
      <small>快照 SHA-256　{item.snapshotSha256}</small>
      {item.reviewerId&&<small>验收实例　{item.reviewerId}</small>}
    </>}
    <VersionActions item={item} {...props}/>
    {item.summary&&<p className="fd-summary">{item.summary}</p>}
    {checks.map((record,i)=>{
      const state=string(record.status)
      return <p className="fd-proof" key={i}>{string(record.name)}　<b>{Object.hasOwn(checkLabels,state)?checkLabels[state]:state}</b>
        {string(record.detail)&&<small>　{string(record.detail)}</small>}</p>
    })}
    {!!item.artifacts.length&&<h3>交付文件 <small>{item.artifacts.length}</small></h3>}
    {item.artifacts.map((artifact,i)=><VersionResource key={i} {...props} item={item} artifact={artifact}/>)}
  </div>
}

export function VersionReview(props:DeliveryProps) {
  const {project,active}=props
  const {versions,accepted,loading,error,refresh:reload}=useVersions(project.id,active,project.acceptedRunId)
  const [query,search]=useState('')
  const [expanded,toggle]=useState<string[]>([])
  const [selected,choose]=useState<string[]>([])
  const [comparing,compare]=useState(false)
  const [changesOnly,filter]=useState(false)
  const [column,page]=useState(0)
  const grid=useRef<HTMLDivElement>(null)
  const terms=query.toLowerCase().trim().split(/\s+/)
  const visible=versions.filter(v=>{
    const text=[caption(v),v.title,v.runId,v.branch,v.identity,v.summary,v.snapshotSha256].join(' ').toLowerCase()
    return terms.every(t=>text.includes(t))
  })
  const chosen=selected.flatMap(id=>versions.find(v=>v.identity===id)??[])
  function pick(v:Version) {
    const values=chosen.map(item=>item.identity)
    choose(values.includes(v.identity)?values.filter(id=>id!==v.identity):[...values,v.identity].slice(0,4))
  }
  const split=comparing&&chosen.length>=2
  const head=project.acceptedRunId
  const rows=split?compareVersions(chosen).filter(row=>!changesOnly||row.changes.some(Boolean)):[]
  function move(index:number) {
    const item=grid.current?.children[index] as HTMLElement|undefined
    if(grid.current&&item)grid.current.scrollLeft=item.offsetLeft
  }
  return <>
    <div className="fd-toolbar">
      {split?<button className="fd-action" onClick={()=>compare(false)}><ArrowLeft size={15}/>返回版本</button>:
        <label className="fd-filter" data-no-context><Search size={15}/>
          <input type="search" aria-label="搜索项目版本" placeholder="搜索版本或运行编号" value={query}
            onChange={e=>search(e.target.value)}/></label>}
      <div className="spacer"/>
      {split&&<button className="fd-action" aria-pressed={changesOnly} onClick={()=>filter(!changesOnly)}>
        <ListFilter size={14}/>只看变化</button>}
      {!split&&versions.length>1&&<button className="fd-action" disabled={chosen.length<2}
        title="勾选 2 至 4 份版本，第一份作为对照基准" onClick={()=>{page(0);compare(true)}}>
        <Columns2 size={15}/>并排对照{chosen.length?' '+chosen.length:''}</button>}
    </div>
    {split&&<div className="fd-pager">
      <IconButton label="上一列版本" icon={ChevronLeft} size={15} disabled={!column} onClick={()=>move(column-1)}/>
      <small>{column+1} / {chosen.length}</small>
      <IconButton label="下一列版本" icon={ChevronRight} size={15} disabled={column>=chosen.length-1} onClick={()=>move(column+1)}/>
    </div>}
    <div className="fd-list" data-scroll key={split?'compare':'list'}>
      {error&&<p role="alert">{error}{!!versions.length&&'　当前显示上次读取的记录。'}
        <button onClick={reload}>重试读取版本</button></p>}
      {loading?<p role="status">正在读取版本…</p>:(!error||versions.length>0)&&<>
        {head&&!accepted.some(v=>v.runId===head)&&<p role="status">当前已验快照未列入版本目录，等待服务更新。</p>}
        {split?<div className="fd-compare" ref={grid} data-scroll
          onScroll={e=>page(Math.round(e.currentTarget.scrollLeft/(e.currentTarget.clientWidth+18)))}
          style={{gridTemplateColumns:'repeat('+chosen.length+',minmax(var(--fd-cell),1fr))'}}>
          {chosen.map((item,i)=><article key={item.identity} data-version={item.identity} style={{gridRow:'1 / span '+(rows.length+1)}}>
            <header>
              <h3>{caption(item)}　<small>{i?'':'对照基准　'}{isAccepted(item)?item.runId===head?'当前已验快照':'已验快照':'Git 提交'}</small></h3>
              <small>{item.identity}</small>
              <VersionActions {...props} item={item}/>
            </header>
            {rows.map(({label,cells,id,changes})=>{
              const value=cells[i]
              return <div key={id} className="fd-field">
                <b>{label}</b>{changes[i]&&<small>　{changes[i]}</small>}
                {value?.file?<VersionResource {...props} item={item} artifact={value.file}/>:
                  value?<p>{value.text}</p>:<small>　此版无对应项</small>}
              </div>
            })}
          </article>)}
          {!rows.length&&<p className="fd-hint">{changesOnly?'未发现差异。':'没有登记摘要、检查或文件。'}</p>}
        </div>:<>
          {versions.length>1&&<p className="fd-hint">勾选 2 至 4 份版本，第一份作为对照基准。</p>}
          {visible.map(item=>{
            const id=item.identity
            const accepted=isAccepted(item)
            const open=expanded.includes(id)
            const change=()=>toggle(prev=>open?prev.filter(k=>k!==id):[...prev,id])
            const order=chosen.indexOf(item)
            const disabled=order===-1&&chosen.length>=4
            const label=caption(item)
            const Icon=accepted?FileCheck2:GitBranch
            const status=accepted?id===head?'当前已验快照':'已验快照':'Git 提交'
            return <article className="fd-version" key={id} data-version={id} onContextMenu={e=>menuFor(e,[
              {label:open?'收起版本':'查看版本',icon:Icon,action:change},
              {label:order===-1?'选入对照':'移出对照',disabled,icon:Columns2,action:()=>pick(item)},
              {label:accepted?'复制运行编号':'复制提交编号',icon:Copy,action:()=>copyText(id)},
              ...(item.snapshotSha256?[{label:'复制快照摘要',icon:Copy,action:()=>copyText(item.snapshotSha256!)}]:[]),
            ])}>
              <div className="fd-version-heading">
                {versions.length>1&&<button className="fd-pick" disabled={disabled} aria-pressed={order!==-1}
                  aria-label={'对照 '+label} onClick={()=>pick(item)}>{order===-1?<Icon size={18}/>:<><Check size={13}/>{order+1}</>}</button>}
                <button className="fd-version-name" aria-expanded={open} onClick={change}>
                  <span><b className="truncate">{label}</b><small>{status}</small><ChevronDown size={14}/></span>
                  <small className="truncate">{item.summary||id}</small>
                </button>
              </div>
              {open&&<VersionDetail item={item} {...props}/>}
            </article>
          })}
          {!visible.length&&<p className="fd-hint">{versions.length?'没有匹配的版本。':'此项目尚无已登记版本。'}</p>}
        </>}
      </>}
    </div>
  </>
}
