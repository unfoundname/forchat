import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { ChevronDown, ChevronUp, Search, X } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { matchIndex, reviewMatches, type Match, type ReviewRow } from './reviewMatches'
import type { Version } from './versionModel'

type Viewport=RefObject<HTMLDivElement|null>
type Bookmark={key:string;index:number;offset:number}

// Store an ordinal and a relative offset only. A section title can contain a
// user request. It must not be copied into the browser's window history.
export function useReadingPosition(viewport:Viewport,storage:string,scope:string) {
  useLayoutEffect(()=>{
    const box=viewport.current!
    const heads=box.querySelector<HTMLElement>('.dm-headings')!
    const anchors=Array.from(box.querySelectorAll<HTMLElement>('[data-dm-anchor]'))
    let pending:Bookmark|undefined
    let timer=0
    function persist() {
      window.clearTimeout(timer)
      if(!pending)return
      try {sessionStorage.setItem(storage,JSON.stringify(pending))}catch { /* Window storage may be unavailable. */ }
      pending=undefined
    }
    function remember() {
      if(!anchors.length||!box.clientHeight)return
      const y=box.scrollTop+heads.offsetHeight
      let lo=0,hi=anchors.length-1
      while(lo<hi) {
        const mid=Math.ceil((lo+hi)/2)
        if(anchors[mid].offsetTop<=y)lo=mid
        else hi=mid-1
      }
      const anchor=anchors[lo]
      pending={key:scope,index:lo,offset:(y-anchor.offsetTop)/Math.max(1,anchor.offsetHeight)}
      window.clearTimeout(timer)
      timer=window.setTimeout(persist,160)
    }
    let initial=0
    try {
      const last=JSON.parse(sessionStorage.getItem(storage)??'null') as Bookmark|null
      if(last?.key===scope&&anchors[last.index]&&Number.isFinite(last.offset)){
        const row=anchors[last.index]
        initial=row.offsetTop-heads.offsetHeight+row.offsetHeight*last.offset
      }
    } catch { /* An unrelated or obsolete record starts at the top. */ }
    box.scrollTop=initial
    box.addEventListener('scroll',remember)
    window.addEventListener('pagehide',persist)
    return ()=>{
      box.removeEventListener('scroll',remember)
      window.removeEventListener('pagehide',persist)
      persist()
    }
  },[viewport,storage,scope])
}

export function Highlight({text,query}:{text:string;query:string}) {
  if(!query)return <>{text}</>
  const escaped=query.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')
  const chunks=text.split(new RegExp('('+escaped+')','iu'))
  return <>{chunks.map((chunk,i)=>i%2?<mark className="dm-match" key={i}>{chunk}</mark>:chunk)}</>
}

type Props={
  rows:ReviewRow[]
  cursor?:Match
  locate:(match?:Match)=>void
  viewport:Viewport
  current:number
  onQuery:(s:string)=>void
  scope:string
  versions:Version[]
  select:(id:string)=>void
}
export function ReviewNavigator({rows,viewport,current,onQuery,scope,versions,select,cursor,locate}:Props) {
  const [value,setValue]=useState('')
  const [searching,show]=useState(false)
  const field=useRef<HTMLInputElement>(null)
  const opener=useRef<HTMLButtonElement>(null)
  const query=value.trim().toLowerCase()
  const matches=useMemo(()=>reviewMatches(rows,query),[rows,query])
  const position=matchIndex(matches,cursor)
  const elsewhere=cursor&&cursor.col>=0&&cursor.col!==current?versions[cursor.col]:undefined
  const operation=query?'匹配':'差异'
  const checking=!query&&rows.some(row=>row.unverified&&row.cells.some(c=>c?.evidence?.state==='核对中'))
  const pending=query?[]:rows.flatMap((row,i)=>row.unverified?row.cells.flatMap((cell,col)=>
    ['无法读取','重名待核对'].includes(cell?.evidence?.state??'')?[{i,col}]:[]):[])
  const message=checking?'核对附件中':matches.length?(position<0?matches.length+' 项'+operation:operation+' '+(position+1)+' / '+matches.length):query?'无匹配':pending.length?'':'无差异'
  function update(s:string) {setValue(s);onQuery(s.trim());locate()}
  function close() {show(false);update('');opener.current?.focus({preventScroll:true})}
  function find() {
    if(!field.current){show(true);return}
    field.current.focus({preventScroll:true})
    field.current.select()
  }
  function step(direction:number) {
    if(!matches.length)return
    const next=position<0?(direction>0?0:matches.length-1):(position+direction+matches.length)%matches.length
    locate(matches[next])
  }
  function nextPending() {
    const next=pending.find(item=>item.i>(cursor?.row??-1)||item.i===cursor?.row&&item.col>current)??pending[0]
    select(versions[next.col].run.id)
    locate({row:next.i,col:next.col})
  }
  useLayoutEffect(()=>locate(),[scope])
  useLayoutEffect(()=>{
    const box=viewport.current
    if(!box||!cursor)return
    const cells=box.querySelectorAll<HTMLElement>('[data-dm-row="'+cursor.row+'"]')
    const head=box.querySelector<HTMLElement>('.dm-headings')
    const cell=cells[cursor.col]??cells[current]
    if(!cell||!head)return
    let point:HTMLElement|undefined
    if(query) {
      point=cursor.occurrence===undefined?cell.querySelector<HTMLElement>('.dm-label .dm-match')??undefined:
        cell.querySelectorAll<HTMLElement>('.dm-text .dm-match,.dm-file .dm-match')[cursor.occurrence]
    } else if(cursor.edit!==undefined) {
      point=cell.querySelectorAll<HTMLElement>('.dm-edit')[cursor.edit]
    }
    point?.setAttribute('data-current','true')
    const offset=point?Math.max(0,point.getBoundingClientRect().top-cell.getBoundingClientRect().top-
      Math.min(82,(box.clientHeight-head.offsetHeight)*.28)):0
    box.scrollTop=cell.offsetTop-head.offsetHeight+offset
    return ()=>{point?.removeAttribute('data-current')}
  },[cursor,query,current,viewport])
  useLayoutEffect(()=>{
    if(searching)field.current?.focus({preventScroll:true})
  },[searching])
  useLayoutEffect(()=>{
    function shortcut(e:KeyboardEvent) {
      const box=viewport.current
      if(!box?.offsetWidth||e.defaultPrevented||e.isComposing||document.querySelector('dialog[open],[role=menu],.file-viewer[data-expanded=true]'))return
      if(e.target instanceof Element && e.target.closest('textarea,input,[contenteditable=true]') && e.target!==field.current)return
      if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='f') {
        e.preventDefault()
        find()
      } else if(e.key==='F7') {
        e.preventDefault()
        step(e.shiftKey?-1:1)
      }
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  })
  return <div className="dm-finder" data-searching={searching} data-no-context>
    <button ref={opener} className="icon-button" aria-label="搜索交付内容" title="搜索章节或正文 · Ctrl + F"
      aria-pressed={searching} onClick={()=>searching?close():find()}><Search size={15}/></button>
    {searching&&<>
      <input ref={field} type="search" aria-label="查找章节或正文" placeholder="章节或正文" value={value}
        onChange={e=>update(e.target.value)} onKeyDown={e=>{
          if(e.nativeEvent.isComposing)return
          if(e.key==='Enter'){e.preventDefault();step(e.shiftKey?-1:1)}
          if(e.key==='Escape'){e.stopPropagation();e.preventDefault();close()}
        }}/>
      <IconButton icon={X} label="关闭交付搜索" size={13} onClick={close}/>
    </>}
    {elsewhere&&<button className="dm-other" title={'将反馈对象切换到 '+elsewhere.run.title}
      onClick={()=>select(elsewhere.run.id)}>查看 V{elsewhere.version}</button>}
    <small role="status" aria-live="polite">{message}</small>
    {!!pending.length&&<button className="dm-other" title="定位待核对的附件" onClick={nextPending}>{pending.length} 项待核对</button>}
    <IconButton icon={ChevronUp} label={'上一处'+operation} size={15} disabled={!matches.length}
      title={'上一处'+operation+' · Shift + F7'} onClick={()=>step(-1)}/>
    <IconButton icon={ChevronDown} label={'下一处'+operation} size={15} disabled={!matches.length}
      title={'下一处'+operation+' · F7'} onClick={()=>step(1)}/>
  </div>
}
