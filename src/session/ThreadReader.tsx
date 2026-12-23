import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUpRight, ChevronDown, ChevronUp, CornerUpLeft, FileText, Search, X } from 'lucide-react'
import { IconButton, Menu } from '../shared/ui'
import { sourceRange } from '../files/fileAnchors'
import type { Run } from '../data/runs'
import type { Turn } from './model'
import type { EntryFocus } from './origins'
import { entryNames, matchingEntries, threadEntries, type EntryKind } from './threadEntries'

type Place={top:number;bottom:boolean;entry?:string;offset?:number}
const places=new Map<string,Place>()
const find=(box:HTMLElement,key:string)=>box.querySelector<HTMLElement>('[data-entry-key="'+CSS.escape(key)+'"]')

// Locate a visible line without walking every paragraph on each scroll.
function position(box:HTMLElement):Place {
  const top=box.scrollTop
  const bottom=box.scrollHeight-top-box.clientHeight<12
  if(!top||bottom)return {top,bottom}
  const bounds=box.getBoundingClientRect()
  const children=box.children
  let lo=0,hi=children.length
  while(lo<hi) {
    const row=(lo+hi)>>1
    if(children[row].getBoundingClientRect().bottom<=bounds.top)lo=row+1
    else hi=row
  }
  const node=children[lo] as HTMLElement|undefined
  const item=node?.dataset.entryKey?node:node?.querySelector<HTMLElement>('[data-entry-key]')
  return {top,bottom,entry:item?.dataset.entryKey,offset:item?item.getBoundingClientRect().top-bounds.top:undefined}
}
function restore(box:HTMLElement,place:Place) {
  const item=place.entry&&find(box,place.entry)
  if(place.bottom)box.scrollTop=box.scrollHeight
  else if(item)box.scrollTop+=item.getBoundingClientRect().top-box.getBoundingClientRect().top-(place.offset??0)
  else box.scrollTop=place.top
}

function reveal(box:HTMLElement,focus:EntryFocus) {
  const target=find(box,focus.key)
  if(!target)return
  const text=target.textContent??''
  const start=focus.offset??(focus.term?text.toLowerCase().indexOf(focus.term.toLowerCase()):-1)
  const needle=focus.term&&start>=0?text.slice(start,start+focus.term.length):''
  const range=needle&&needle.toLowerCase()===focus.term?.toLowerCase()
    ?sourceRange(target,text,{token:focus.key,text:needle,offset:start}):undefined
  target.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})
  const rect=range?.getClientRects()[0]
  if(rect)box.scrollTop+=rect.top-box.getBoundingClientRect().top-box.clientHeight*.42
  if(range&&CSS.highlights) CSS.highlights.set('thread-source',new Highlight(range))
  else target.dataset.located='true'
  return ()=>{
    CSS.highlights?.delete('thread-source')
    delete target.dataset.located
  }
}

type Options={
  key:string;turns:Turn[];runs:Run[];active:boolean;previewId?:string
  focusEntry?:EntryFocus;focusTurnId?:string;show:()=>void;disabled:boolean;showOutput:(runId:string,id:string)=>void
}
export function useThreadReader({key,turns,runs,active,previewId,focusEntry,focusTurnId,show,disabled,showOutput}:Options) {
  const log=useRef<HTMLDivElement>(null)
  const field=useRef<HTMLInputElement>(null)
  const focusTurn=useRef(focusTurnId)
  const latest=useRef(false)
  const visible=useRef(active)
  const [away,setAway]=useState(false)
  const [origin,remember]=useState<Place>()
  const [opened,open]=useState(false)
  const [query,search]=useState('')
  const [kind,filter]=useState<EntryKind>()
  const [index,select]=useState(0)
  const [target,mark]=useState<EntryFocus>()
  const entries=useMemo(()=>opened?threadEntries(turns,runs,true):[],[opened,turns,runs])
  const found=useMemo(()=>matchingEntries(entries,query,'',kind).flatMap<EntryFocus>(hit=>{
    const text=hit.text.toLowerCase()
    if(hit.output)return [{key:hit.key,output:hit.output}]
    const matches:EntryFocus[]=[]
    for(let p=text.indexOf(hit.term);p>=0;p=text.indexOf(hit.term,p+hit.term.length))
      matches.push({key:hit.key,term:hit.term,offset:p})
    return matches
  }),[entries,query,kind])
  const current=Math.min(index,Math.max(0,found.length-1))
  const result=opened?found[current]:undefined
  function clear(){open(false);mark(undefined)}
  function jump(focus:EntryFocus) {
    if(log.current)remember(position(log.current))
    open(false);mark(focus);show()
  }
  function begin() {
    if(disabled)return
    if(opened&&active){field.current?.focus();field.current?.select();return}
    if(log.current)remember(position(log.current))
    mark(undefined)
    open(true);select(0);show()
  }
  function end() {
    clear()
    if(origin&&log.current)restore(log.current,origin)
    remember(undefined)
  }
  function toEnd() {
    clear();remember(undefined)
    if(log.current)log.current.scrollTop=log.current.scrollHeight
  }
  function afterSend() {
    latest.current=true
    clear();remember(undefined)
  }
  useLayoutEffect(()=>{
    if(!focusEntry)return
    if(log.current)remember(places.get(key)??{top:0,bottom:true})
    open(false);mark(focusEntry);show()
  },[focusEntry])
  useLayoutEffect(()=>{
    if(!active&&visible.current)clear()
    visible.current=active
    const box=log.current
    if(!box||!active)return
    const before=places.get(key)
    const turn=focusTurn.current&&box.querySelector<HTMLElement>('[data-turn="'+CSS.escape(focusTurn.current)+'"]')
    const initial=previewId&&previewId!==runs.at(-1)?.id&&box.querySelector<HTMLElement>('[data-message="'+CSS.escape(previewId)+'"]')
    if(turn)(turn.querySelector('.pending-task')??turn).scrollIntoView({block:'center'})
    else if(latest.current)box.scrollTop=box.scrollHeight
    else if(before)restore(box,before)
    else if(initial)initial.scrollIntoView({block:'start'})
    else box.scrollTop=box.scrollHeight
    focusTurn.current=undefined
    latest.current=false
    function save() {
      if(!box?.clientHeight)return
      const place=position(box)
      places.delete(key);places.set(key,place)
      if(places.size>80)places.delete(places.keys().next().value!)
      setAway(box.scrollHeight-box.scrollTop-box.clientHeight>Math.max(160,box.clientHeight*.65))
    }
    save()
    box.addEventListener('scroll',save,{passive:true})
    return ()=>{box.removeEventListener('scroll',save)}
  },[key,active,turns.length])
  useLayoutEffect(()=>{
    const box=log.current
    if(!active||!box)return
    const focus=result??target
    if(!focus)return
    let cleanup=reveal(box,focus)
    if(!cleanup)return
    if(opened) {
      let width=box.clientWidth,height=box.clientHeight
      const observer=new ResizeObserver(()=>{
        if(width===box.clientWidth&&height===box.clientHeight)return
        width=box.clientWidth;height=box.clientHeight
        cleanup?.()
        cleanup=reveal(box,focus)
      })
      observer.observe(box)
      return ()=>{observer.disconnect();cleanup?.()}
    }
    const timer=setTimeout(cleanup,2600)
    return ()=>{clearTimeout(timer);cleanup?.()}
  },[active,result?.key,result?.term,result?.offset,result?.output?.fileId,target,opened])
  useLayoutEffect(()=>{
    if(disabled)return
    function keydown(e:KeyboardEvent) {
      if(e.defaultPrevented||e.isComposing||document.querySelector('dialog[open], [role=menu]'))return
      if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='f'&&!e.shiftKey&&!e.altKey) {
        if((e.target as Element)?.closest?.('.preview-desk'))return
        e.preventDefault()
        begin()
      } else if(opened&&e.key==='Escape') {e.preventDefault();end()}
    }
    window.addEventListener('keydown',keydown)
    return ()=>window.removeEventListener('keydown',keydown)
  })
  function step(delta:number) {
    if(found.length)select((current+delta+found.length)%found.length)
  }
  const output=result?.output
  const findBar=opened&&<><div className="thread-find" role="search" data-no-context>
    <Search size={15}/>
    <input ref={field} autoFocus value={query} aria-label="搜索会话内容" placeholder="查找消息或附件"
      onChange={e=>{search(e.target.value);select(0)}}
      onKeyDown={e=>{
        if(e.nativeEvent.isComposing||e.keyCode===229)return
        if(e.key==='Enter'){e.preventDefault();step(e.shiftKey?-1:1)}
      }}/>
    <Menu label="搜索消息类型" className="thread-kind" choices={([undefined,...Object.keys(entryNames)] as (EntryKind|undefined)[]).map(k=>({
      label:k?entryNames[k]:'全部',selected:kind===k,action:()=>{filter(k);select(0)},
    }))}>{kind?entryNames[kind]:'全部'}<ChevronDown size={13}/></Menu>
    <small role="status">{query.trim()?found.length?(current+1)+' / '+found.length:'无结果':''}</small>
    <IconButton icon={ChevronUp} label="上一条匹配" size={15} disabled={found.length<2} onClick={()=>step(-1)}/>
    <IconButton icon={ChevronDown} label="下一条匹配" size={15} disabled={found.length<2} onClick={()=>step(1)}/>
    <IconButton icon={X} label="关闭会话搜索" size={15} onClick={clear}/>
  </div>
    {output&&<button className="thread-output" aria-label={'预览匹配文件 '+output.name} onClick={()=>showOutput(output.runId,output.fileId)}>
      <FileText size={14}/><span className="truncate">{output.name}</span><small>{output.category}</small><ArrowUpRight size={14}/>
    </button>}
  </>
  const controls=active&&!opened&&(away||origin)&&<div className="thread-jumps">
    {origin&&<button onClick={end}><CornerUpLeft size={14}/>返回原位置</button>}
    {away&&<button onClick={toEnd}><ArrowDown size={14}/>回到最新</button>}
  </div>
  return {log,focusTurn,findBar,controls,jump,afterSend,begin,opened,clear}
}
