import type { FileReveal } from '../files/fileAnchors'
import { useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, ArrowUp, Check, ChevronDown, Columns2, FolderClosed, GitCompareArrows, ListFilter,
  MessageSquare, Quote, Search, SlidersHorizontal, X } from 'lucide-react'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { usePreference, hasPendingConflict, revealConflict } from '../shared/preferences'
import { menuFor, copyText } from '../shared/context'
import { Workspace } from '../workspace/Workspace'
import type { Monitor } from '../dispatch/model'
import type { FileItem } from '../files/files'
import { LinkedViewer } from '../files/LinkedViewer'
import { sampleOf } from '../data/sessionSamples'
import { DeliveryMatrix } from './DeliveryMatrix'
import { hasResult, projectVersions, runStage, type Version } from './versionModel'
import './deliveryReview.css'

type History=ReturnType<typeof projectVersions>
type Mode='content'|'requirements'|'evidence'
type Note={text:string;versionLabel?:string;field?:string;excerpt?:string;fileId?:string;offset?:number;originId?:string}
type Position={keys:string;activeId:string;mode:Mode;changesOnly:boolean}
const modes:Record<Mode,string>={content:'交付内容',requirements:'需求与条件',evidence:'验收证据'}
const label=({run,version}:Version)=>'V'+version+' · '+run.title
export function suggestPair(history:History,current?:string) {
  const rows=history.rows.filter(v=>hasResult(v.run))
  for(const target of rows) {
    if(current&&target.run.id!==current)continue
    const prior=rows.filter(v=>v.root===target.root&&v.version<target.version).sort((a,b)=>b.version-a.version)
    const base=prior.find(v=>v.run.id===(target.run.revisionOf??target.run.baseRunId))??prior[0]
    if(base)return base.run.id+','+target.run.id
  }
  return current??'select'
}

function ChooseVersions({rows,initial,close,commit,accepted}:{
  rows:Version[];initial:string[];close:()=>void;commit:(ids:string[])=>void;accepted:string[]
}) {
  const [ids,update]=useState(initial)
  const [text,search]=useState('')
  const choices=rows.filter(v=>[label(v),v.session.title,v.run.id,sampleOf(v.run).artifactTitle].join(' ').toLowerCase().includes(text.toLowerCase().trim()))
  return <Dialog label="选择交付版本" dismiss={close} className="review-picker">
    <label className="dr-filter" data-no-context><Search size={16}/><input placeholder="搜索任务、会话或版本" aria-label="搜索交付版本"
      value={text} onChange={e=>search(e.target.value)}/></label>
    <div className="dr-options">{choices.map(v=>{
      const {run,session}=v
      const order=ids.indexOf(run.id)
      return <button key={run.id} aria-pressed={order>=0} disabled={order<0&&ids.length>=4}
        onClick={()=>update(order>=0?ids.filter(id=>id!==run.id):[...ids,run.id])}>
        <span className="dr-order">{order>=0?order+1:<Columns2 size={14}/>}</span>
        <span><b className="truncate">{label(v)}</b><small className="truncate">{session.title} · 第 {v.order} 次运行</small></span>
        <small>{order===0?'基准':runStage(run,accepted)}</small>
      </button>
    })}</div>
    {!choices.length&&<p>{rows.length?'没有匹配的版本':'当前项目还没有完成的交付。'}</p>}
    <footer><span>{rows.length<2?'至少需要两份已完成的交付':'按选择顺序排列，第一份是基准'}</span>
      <button className="mod-button primary" disabled={ids.length<2} onClick={()=>commit(ids)}>开始对照 {ids.length} / 4</button></footer>
  </Dialog>
}

type PendingQuote={id:string;quote:Omit<Note,'text'>}
type SendResult={error?:string;id?:string;proposal?:string}
type OpenFile={id:string;item:FileItem;reveal?:FileReveal}

// Subscribe to draft updates here, so typing doesn't rerender every paragraph
// and column of a long report. The draft follows the run through reordering.
function ReviewComposer({current,monitor,history,pending,consume,file,result,notify}:{
  current:Version;monitor:Monitor;history:History;pending?:PendingQuote;consume:()=>void
  file:(item:OpenFile)=>void;result?:SendResult;notify:(next:SendResult)=>void
}) {
  const {run,session}=current
  const {store}=monitor
  const repo=monitor.repo!
  const input=useRef<HTMLTextAreaElement>(null)
  // Older installations stored every version under a single project key.
  // Keep that copy read-only and let each version evolve independently.
  const [legacy]=useState<Record<string,Note>>(()=>{
    try {return JSON.parse(localStorage.getItem('workbench.v1.review-drafts.'+repo.id)??'{}')??{}}
    catch {return {}}
  })
  const draftKey='review-drafts.'+run.id+'.'+repo.id
  const [note,save]=usePreference<Note>(draftKey,legacy[run.id]||{text:''})
  useLayoutEffect(()=>{
    if(!pending||pending.id!==run.id)return
    save(old=>({text:old.text,...pending.quote}))
    consume()
    input.current?.focus({preventScroll:true})
  },[pending,save,run.id])
  function locateQuote() {
    const id=note.originId??run.id
    const item=history.versions.has(id)&&store.filesFor(id).find(f=>f.id===note.fileId)
    if(!item) {
      notify({error:'原文件已不可用，引用文字仍保留。'})
      return
    }
    file({id,item:{...item,runId:id},reveal:{text:note.excerpt,offset:note.offset,token:crypto.randomUUID()}})
  }
  function send() {
    if(!note.text.trim())return
    if(hasPendingConflict(draftKey))return revealConflict(draftKey)
    try {
      const reference=['并排验收',label(current),note.field].filter(Boolean).join(' / ')
      const next=store.addTurn(session.id,{body:note.text.trim(),source:run.id,reference,referenceText:note.excerpt,
        referenceOrigin:note.fileId?{kind:'file',fileId:note.fileId,runId:note.originId??run.id,offset:note.offset}:undefined},true,run.id)
      save({text:''})
      notify(next.runId?{id:next.runId}:{proposal:next.id})
    } catch(e){notify({error:e instanceof Error?e.message:'发送失败，意见已保留。'})}
  }
  return <>
    {note.field&&<div className="dr-quote"><Quote size={14}/>
      {note.fileId?<button className="dr-source-link" aria-label="定位对照引用" title={note.excerpt||note.field} onClick={locateQuote}>
        <span className="truncate">{note.field}　{note.excerpt}</span><ArrowRight size={13}/>
      </button>:<span className="truncate" title={note.excerpt||note.field}>{note.field}　{note.excerpt}</span>}
      <IconButton icon={X} label="取消对照引用" size={14} onClick={()=>save({text:note.text,versionLabel:label(current)})}/></div>}
    {result?.error&&<p role="alert">{result.error}</p>}
    <div className="dr-send">
      <textarea rows={1} ref={input} aria-label="版本修改要求" value={note.text} placeholder={'给 V'+current.version+' 提修改要求…'}
        onChange={e=>{save({...note,text:e.target.value,versionLabel:label(current)});if(result?.id||result?.proposal||result?.error)notify({})}}
        onKeyDown={e=>{if(!e.nativeEvent.isComposing&&e.key==='Enter'&&(e.metaKey||e.ctrlKey)){e.preventDefault();send()}}}/>
      <IconButton icon={ArrowUp} label="发送版本反馈" className="send" disabled={!note.text.trim()} onClick={send}/>
    </div>
  </>
}

export function DeliveryReview({history,monitor,track}:{history:History;monitor:Monitor;track:Monitor['select']}) {
  const {store}=monitor
  const repo=monitor.repo!
  const view=monitor.workspace!
  const rows=history.rows.filter(v=>hasResult(v.run))
  const versions=[...new Set(view.compare!.split(','))].flatMap(id=>rows.find(v=>v.run.id===id)??[]).slice(0,4)
  const ids=versions.map(v=>v.run.id)
  const positionKey='workbench.v1.review-position.'+monitor.pageId+'.'+repo.id
  const keys=[...ids].sort().join(',')
  const [initial]=useState<Position|undefined>(()=>{
    try {
      const saved=JSON.parse(sessionStorage.getItem(positionKey)??'null')
      if(saved?.keys===keys&&ids.includes(saved.activeId)&&Object.hasOwn(modes,saved.mode))return saved
    } catch { /* A fresh window starts at the latest delivery. */ }
  })
  const [pick,choose]=useState(false)
  const [mode,switchMode]=useState<Mode>(initial?.mode??'content')
  const [changesOnly,restrict]=useState(initial?.changesOnly===true)
  const [activeId,setActive]=useState(initial?.activeId??'')
  const effectiveId=ids.includes(activeId)?activeId:ids.at(-1)
  useLayoutEffect(()=>{
    if(ids.length<2||!effectiveId)return
    try {sessionStorage.setItem(positionKey,JSON.stringify({keys,activeId:effectiveId,mode,changesOnly}))}
    catch { /* The current review still works without browser storage. */ }
  },[keys,effectiveId,positionKey,mode,changesOnly])
  const [selected,file]=useState<OpenFile>()
  const [expanded,expand]=useState(false)
  const [pending,setPending]=useState<PendingQuote>()
  const [feedback,notify]=useState<Record<string,SendResult>>({})
  function exit(){monitor.browse({...view,compare:undefined})}
  function commit(next:string[]) {
    choose(false);file(undefined)
    monitor.browse({...view,compare:next.join(',')})
  }
  const dialog=(pick||versions.length<2)&&<ChooseVersions rows={rows} initial={ids} accepted={store.accepted}
    close={()=>versions.length<2?exit():choose(false)} commit={commit}/>
  if(versions.length<2)return <Workspace header={<div className="dr-title"><IconButton label="返回交付物" icon={ArrowLeft} onClick={exit}/><h1>并排验收</h1></div>}
    panels={[{id:'select',content:dialog}]}/>
  const current=versions.find(v=>v.run.id===activeId)??versions.at(-1)!
  const {run,session}=current
  const revisions=store.revisions.get(run.id)??[]
  const result=feedback[run.id]
  const submitted=store.records.find(r=>r.id===result?.id)
  const comparable=versions.every(v=>v.root===versions[0].root)
  function select(id:string) {
    setActive(id)
    if(selected&&selected.id!==id)file(undefined)
  }
  function quote(id:string,field:string,text:string,item?:FileItem,offset?:number,originId?:string) {
    const source=versions.find(v=>v.run.id===id)
    if(!source)return
    select(id)
    const trimmed=text.trim()
    const end=/[\uD800-\uDBFF]/.test(trimmed[599])?599:600
    setPending({id,quote:{versionLabel:label(source),field,excerpt:trimmed.slice(0,end)||undefined,
      fileId:item?.id,originId,offset:offset==null?undefined:offset+text.length-text.trimStart().length}})
  }
  const changeBase=()=>commit([current.run.id,...ids.filter(id=>id!==current.run.id)])
  const top=<div className="dr-header">
    <div className="dr-title">
      <IconButton icon={ArrowLeft} label="返回交付物" onClick={exit}/>
      <button className="dr-project" onClick={exit}><FolderClosed size={15}/><span className="truncate">{repo.project}</span></button>
      <h1>并排验收</h1>
      <span className="spacer"/>
      {!comparable&&<small className="dr-different">跨需求对照</small>}
      <button className="mod-button" aria-label="调整对照版本" onClick={()=>choose(true)}><SlidersHorizontal size={15}/>调整版本</button>
      <IconButton label="交换前两版" icon={GitCompareArrows} onClick={()=>{setActive(run.id);commit([ids[1],ids[0],...ids.slice(2)])}}/>
    </div>
    {dialog}
  </div>
  const views=(
      <div className="switcher" role="group" aria-label="验收视角">
        {(Object.keys(modes) as Mode[]).map(k=><button key={k} aria-pressed={mode===k} onClick={()=>switchMode(k)}>{modes[k]}</button>)}
      </div>
  )
  const filter=(
      <button className="mod-button dr-changes" aria-pressed={changesOnly} aria-label="只看变化" onClick={()=>restrict(!changesOnly)}>
        <ListFilter size={15}/><span>只看变化</span></button>
  )
  const footer=<footer className="dr-footer">
    <div className="dr-target" onContextMenu={e=>{
      if((e.target as Element).closest('textarea'))return
      menuFor(e,[
        {label:'打开来源会话',icon:MessageSquare,action:()=>monitor.discuss(run)},
        {label:'设为基准',icon:GitCompareArrows,disabled:ids[0]===run.id,action:changeBase},
        {label:'复制运行编号',action:()=>void copyText(run.id)},
      ])
    }}>
      <Menu label="选择验收对象" className="mod-button dr-current" align="left"
        choices={versions.map(v=>({key:v.run.id,label:label(v),selected:v===current,action:()=>select(v.run.id)}))}>
        <span className="truncate">当前 {label(current)}</span><ChevronDown size={13}/>
      </Menu>
      <button className="mod-button dr-origin" onClick={()=>monitor.discuss(run)} title={session.title}><MessageSquare size={14}/>来源会话</button>
      {!!revisions.length&&<Menu label="此版后续修改" filterLabel="搜索后续修改" className="mod-button dr-history" align="left"
        choices={revisions.map((item,n)=>({key:item.key,
          label:(n+1)+' · '+(item.run?runStage(item.run,store.accepted):'待确认')+' · '+item.title,
          action:()=>item.run?monitor.discuss(item.run):monitor.openSession(session.id,run,item.turnId)
        }))}><span>后续修改</span>{revisions.length}<ChevronDown size={13}/></Menu>}
      <span className="spacer"/>
      {submitted&&<button className="mod-button dr-follow" onClick={()=>monitor.discuss(submitted)}>查看新需求<ArrowRight size={14}/></button>}
      {result?.proposal&&<button className="mod-button dr-follow" onClick={()=>monitor.openSession(session.id,run,result.proposal)}>查看提议<ArrowRight size={14}/></button>}
      {run.status==='review'&&!run.checks?.some(c=>c.status==='fail')?
        <button className="mod-button primary" aria-label={'验收通过 V'+current.version} onClick={()=>store.accept(run)}>
          <Check size={14}/>验收通过</button>:
        <small>{runStage(run,store.accepted)}</small>}
    </div>
    <ReviewComposer current={current} monitor={monitor} history={history} pending={pending} consume={()=>setPending(undefined)}
      file={file} result={result} notify={next=>notify(old=>({...old,[run.id]:next}))}/>
  </footer>
  return <Workspace split="delivery" header={top} panels={[{id:'compare-deliveries',content:<>
    <DeliveryMatrix versions={versions} activeId={run.id} store={store} mode={mode} changesOnly={changesOnly}
      views={views} filter={filter} positionKey={positionKey}
      select={select} quote={quote} openFile={(id,item)=>file({id,item:{...item,runId:id}})}
      openRun={id=>{const source=history.versions.get(id);if(source)monitor.discuss(source.run)}}/>
    {footer}</>}]} companion={selected&&<LinkedViewer key={selected.id+selected.item.id} active expanded={expanded} onExpandedChange={expand}
      file={selected.item} initialReveal={selected.reveal} store={store} sessionId={history.versions.get(selected.id)?.session.id} track={track}
      openSession={monitor.openSession} close={()=>file(undefined)}/>}/>
}
