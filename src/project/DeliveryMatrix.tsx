import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type ReactNode } from 'react'
import { ArrowUpRight, Check, ChevronLeft, ChevronRight, Copy, FileText, Monitor, Quote, RefreshCw } from 'lucide-react'
import type { ConversationStore } from '../session/model'
import { FileIcon } from '../files/FileList'
import { fileKind, fileSize, type FileItem } from '../files/files'
import { copyText, menuFor } from '../shared/context'
import { IconButton } from '../shared/ui'
import { sampleOf } from '../data/sessionSamples'
import { deliveryDocument } from '../files/runFiles'
import { selectionIn } from '../files/fileAnchors'
import { withChanges, type Match } from './reviewMatches'
import { ChangedPassage, ChangeText } from './ChangedPassage'
import { deliveryRows, type DeliveryMode } from './deliveryRows'
import { fingerprints, type Fingerprints } from './evidenceFiles'
import { EvidenceDiff } from './EvidenceDiff'
import { runStage, type Version } from './versionModel'
import { Highlight, ReviewNavigator, useReadingPosition } from './ReviewNavigator'
import './deliveryMatrix.css'

type Props={
  versions:Version[]
  store:ConversationStore
  activeId:string
  mode:DeliveryMode
  changesOnly:boolean
  views:ReactNode
  filter:ReactNode
  positionKey:string
  select:(id:string)=>void
  quote:(id:string,field:string,text:string,file?:FileItem,offset?:number,originId?:string)=>void
  openFile:(id:string,file:FileItem)=>void
  openRun:(id:string)=>void
}

function selection(cell:Element|null) {
  const body=cell?.querySelector<HTMLElement>('.dm-text')
  return body?selectionIn(body):undefined
}

export function DeliveryMatrix({versions,store,activeId,mode,changesOnly,select,quote,openFile,openRun,views,filter,positionKey}:Props) {
  const viewport=useRef<HTMLDivElement>(null)
  const current=Math.max(0,versions.findIndex(v=>v.run.id===activeId))
  const ids=versions.map(v=>v.run.id).join('/')
  const [query,search]=useState('')
  const [cursor,locate]=useState<Match>()
  const targets=useRef({select,versions})
  useLayoutEffect(()=>{targets.current={select,versions}})
  const [hashes,setHashes]=useState<Fingerprints>(()=>new Map())
  const [attempt,retry]=useState(0)
  const all=useMemo(()=>deliveryRows(versions,store,mode,hashes).map(withChanges),
    [ids,mode,store.records,store.inbox,store.accepted,hashes])
  const inputs=all.flatMap(row=>row.cells.flatMap(c=>c?.evidence?c.files!:[]))
  const fileKey=JSON.stringify(inputs.map(f=>f.id).sort())
  useEffect(()=>{
    if(!inputs.length) {
      if(hashes.size)setHashes(new Map())
      return
    }
    const controller=new AbortController()
    fingerprints(inputs,controller.signal).then(next=>{if(!controller.signal.aborted)setHashes(next)})
    return ()=>controller.abort()
  },[fileKey,attempt])
  const rows=useMemo(()=>changesOnly?all.filter(row=>row.unverified||row.changes.some(Boolean)):all,[all,changesOnly])
  function citeText(n:number,i:number,text:string,position=0,feedbackTo=i) {
    const {run,version}=versions[i],row=rows[n],value=row.cells[i]
    const target=versions[feedbackTo].run.id
    const field=i===feedbackTo?row.label:row.label+' · 已移除，原文见 V'+version+'「'+run.title+'」'
    if(!value)return
    if(value.paragraphIndex!=null) {
      const file=store.filesFor(run.id).find(f=>f.resource==='delivery-files')
      const start=deliveryDocument(run).offsets[value.paragraphIndex]
      if(file&&start!=null&&file.text?.startsWith(text,start+position))
        return quote(target,field,text,file,start+position,run.id)
    }
    quote(target,field,text)
  }
  useLayoutEffect(()=>{
    const box=viewport.current!
    const single=()=>!!box.clientWidth&&(box.querySelector<HTMLElement>('.dm-head')?.offsetWidth??0)>=box.clientWidth-1
    const reveal=()=>{
      const head=box.querySelectorAll<HTMLElement>('.dm-head')[current]
      if(!head)return
      const x=head.offsetLeft-box.scrollLeft
      if(single()||x<0||x+head.offsetWidth>box.clientWidth+1)box.scrollLeft=head.offsetLeft
    }
    let timer=0
    let lastX=box.scrollLeft
    const align=()=>{
      clearTimeout(timer)
      if(!box.clientWidth||!single())return
      const index=Math.round(box.scrollLeft/box.clientWidth)
      const {versions,select}=targets.current
      if(index!==current&&versions[index])select(versions[index].run.id)
    }
    const scroll=()=>{
      if(box.scrollLeft===lastX)return
      lastX=box.scrollLeft
      clearTimeout(timer)
      timer=window.setTimeout(align,150)
    }
    reveal()
    const resize=new ResizeObserver(reveal)
    resize.observe(box)
    box.addEventListener('scroll',scroll)
    box.addEventListener('scrollend',align)
    return ()=>{
      clearTimeout(timer)
      resize.disconnect()
      box.removeEventListener('scroll',scroll)
      box.removeEventListener('scrollend',align)
    }
  },[current,ids])
  const scope=ids+'|'+mode+'|'+changesOnly+'|'+rows.length
  useReadingPosition(viewport,positionKey+'.'+mode+(changesOnly?'.changes':'.all'),scope)

  return <div className="delivery-matrix" role="region" aria-label="交付对照表">
    <div className="dr-toolbar">
    {views}
    <ReviewNavigator rows={rows} viewport={viewport} current={current} onQuery={search} scope={scope}
      versions={versions} select={select} cursor={cursor} locate={locate}/>
    {filter}
    <div className="dm-navigation">
      <IconButton label="上一份交付" size={15} icon={ChevronLeft} disabled={current===0}
        onClick={()=>select(versions[current-1].run.id)}/>
      <span>{current+1} / {versions.length}<span className="dm-swipe">　左右滑动查看</span></span>
      <IconButton label="下一份交付" size={15} icon={ChevronRight} disabled={current===versions.length-1}
        onClick={()=>select(versions[current+1].run.id)}/>
    </div>
    </div>
    {!query&&cursor&&rows[cursor.row]&&<ChangedPassage row={rows[cursor.row]} match={cursor} versions={versions}
      quote={(i,text,offset,target)=>citeText(cursor.row,i,text,offset,target)} close={()=>locate(undefined)}/>}
    <div className="dm-scroll" ref={viewport} tabIndex={0}>
      <div className="dm-grid" style={{'--dm-col-count':versions.length} as CSSProperties}>
        <div className="dm-headings">
          {versions.map(({run,version,session,order},index)=>{
            const label=sampleOf(run)?.artifactTitle??run.title
            return <button className="dm-head" key={run.id} data-run-id={run.id} aria-pressed={run.id===activeId}
              aria-label={'选中 V'+version+' '+run.title} title={session.title+' · 第 '+order+' 次运行 · '+run.title}
              onClick={()=>select(run.id)}
              onContextMenu={event=>menuFor(event,[
                {label:'选中此版本',icon:Check,action:()=>select(run.id)},
                {label:'查看完整交付',icon:ArrowUpRight,action:()=>openRun(run.id)},
                {label:'复制运行编号',icon:Copy,action:()=>copyText(run.id)},
              ])}>
              <span className="dm-id"><b>V{version}</b>{index===0&&<span>基准</span>}
                <span className="truncate">{runStage(run,store.accepted)}</span>
                {run.id===activeId&&<Check size={15}/>}</span>
              <strong className="truncate">{label}</strong>
              <span className="truncate dm-source">{run.title}　{run.workflow}{run.workflowVersion&&' v'+run.workflowVersion}</span>
            </button>
          })}
        </div>
        {rows.map((row,n)=>row.cells.map((value,index)=>{
          const {run}=versions[index]
          const change=row.changes[index]
          const state=value?.evidence?.state
          const source=(i:number)=>{
            const {run,version}=versions[i]
            const cell=row.cells[i]
            if(cell?.files?.length!==1)return
            const item=cell.files[0]
            const order=cell.evidence?.ordinal
            return {id:run.id,version,title:run.title,file:item,field:row.label+' · '+item.name+(order?' · 第 '+order+' 份':'')}
          }
          const here=source(index)
          const baseline=here&&change==='修改'?source(0):undefined
          const active=cursor?.row===n
          const partner=active&&cursor.col>0?cursor.col:current||1
          const edits=row.edits[index||partner]
          const cite=(excerpt?:{value:string;offset:number})=>here?quote(run.id,here.field,'',here.file):
            citeText(n,index,excerpt?.value??value!.text,excerpt?.offset)
          function spot(el:EventTarget) {
            const edit=(el as Element).closest<HTMLElement>('[data-edit-index]')
            if(edit)return {row:n,col:index||partner,edit:Number(edit.dataset.editIndex)}
          }
          const context=(event:MouseEvent<HTMLDivElement>)=>{
            const cell=event.currentTarget
            const excerpt=selection(cell)
            const hit=spot(event.target)
            menuFor(event,[
              ...hit&&!excerpt?[{label:'对照这处改动',icon:ArrowUpRight,action:()=>locate(hit)}]:[],
              ...value?[{label:excerpt?'引用所选文字':'引用这一项',icon:Quote,action:()=>cite(excerpt)},
                {label:excerpt?'复制所选文字':'复制内容',icon:Copy,action:()=>copyText(excerpt?.value??value.text)}]:[],
              {label:'查看完整交付',icon:ArrowUpRight,action:()=>openRun(run.id)},
            ])
          }
          return <div key={row.id+run.id} className="dm-cell" data-field={row.label} data-run-id={run.id}
            data-dm-row={n} data-dm-anchor={index===0?'true':undefined}
            data-change={change} data-located={active||undefined} data-file-state={state} data-active={run.id===activeId} onContextMenu={context}
            onClick={e=>{
              if((e.target as Element).closest('button')||selection(e.currentTarget))return
              const hit=spot(e.target)
              if(hit)locate(hit)
              else select(run.id)
            }}>
            <div className="dm-label">
              <b><Highlight text={row.label} query={query}/></b>
              {change&&<small>{change==='修改'&&value?.evidence?'内容修改':change}</small>}
              {!!index&&!query&&edits?.length>1&&<button className="dm-count" aria-label={'查看'+row.label+'中的 '+edits.length+' 处改动'}
                onClick={()=>locate({row:n,col:index,edit:0})}>{edits.length} 处</button>}
              {state&&<small>{state}</small>}
              {state==='无法读取'&&<IconButton label="重新核对附件" icon={RefreshCw} size={13}
                onClick={()=>{setHashes(new Map());retry(n=>n+1)}}/>}
              {value&&<IconButton label={'引用 '+(value.evidence&&here?here.field:row.label)+' · '+run.title} icon={Quote} size={14}
                onMouseDown={e=>e.preventDefault()} onClick={e=>cite(selection(e.currentTarget.closest('.dm-cell')))}/>}
            </div>
            {!value?<span className="dm-absent">{change==='移除'?'此版已移除':'此版无对应项'}</span>:
              value.files?value.files.map(file=><button className="dm-file" key={file.id} title={file.path??file.name}
                onClick={()=>{select(run.id);openFile(run.id,file)}}
                onContextMenu={e=>menuFor(e,[
                  {label:'查看文件',icon:FileText,action:()=>{select(run.id);openFile(run.id,file)}},
                  {label:'引用文件',icon:Quote,action:()=>quote(run.id,here?.field??row.label+' · '+file.name,'',file)},
                  {label:'复制文件名',icon:Copy,action:()=>copyText(file.name)},
                ])}>
                <FileIcon file={file} size={16}/><span className="truncate"><Highlight text={file.name} query={query}/></span>
                {value.evidence?.ordinal&&<small>第 {value.evidence.ordinal} 份</small>}<small>{fileSize(file.size)}</small>
              </button>):
              value.prototype?<button className="dm-file" onClick={()=>openRun(run.id)}>
                <Monitor size={16}/>打开交互预览<ArrowUpRight size={15}/></button>:
              <p className="dm-text">{query?<Highlight text={value.text} query={query}/>:<ChangeText text={value.text} base={index===0} edits={edits}
                selected={active&&(index===cursor.col||index===0)?cursor.edit:undefined}/>}</p>}
            {here&&baseline&&baseline.file.name===here.file.name&&fileKind(here.file)==='text'&&fileKind(baseline.file)==='text'&&
              <EvidenceDiff key={baseline.file.id+here.file.id} base={baseline} current={here} quote={quote} select={select}
                openFile={(id,item)=>{select(id);openFile(id,item)}}/>}
          </div>
        }))}
      </div>
      {!rows.length&&<p className="dm-empty">{changesOnly?'当前对照项与基准一致':'暂无可对照的记录'}</p>}
    </div>
  </div>
}
