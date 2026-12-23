import {useEffect,useLayoutEffect,useRef,useState} from 'react'
import {BookOpen,ChevronDown,ChevronLeft,ChevronRight,Copy,FolderClosed,Search,X} from 'lucide-react'
import {Glyph} from '../../shared/Glyph'
import {copyText,menuFor} from '../../shared/context'
import {IconButton,Menu} from '../../shared/ui'
import {PageTabs} from '../../shared/PageTabs'
import {Workspace} from '../../workspace/Workspace'
import {MessageText} from '../chat/MessageText'
import {segment} from '../api'
import type {Raw} from '../types'
import {caption,Notice,records,useRead,when} from './read'
import {useKnowledgeActions,type Entry,type Preview} from './KnowledgeActions'
import '../../knowledge/knowledge.css'

const size=40
function readScopes(data:Raw) {
  const scopes=records(data.scopes).map(item=>{
    if(typeof item.scope!=='string'||!/^(?:personal|project:[A-Za-z0-9][\w-]{0,63})$/.test(item.scope))throw Error()
    return {id:item.scope,name:caption(item.name)||item.scope}
  })
  if(new Set(scopes.map(s=>s.id)).size!==scopes.length)throw Error()
  return {scopes,enabled:typeof data.enabled==='boolean'?data.enabled:undefined}
}

function readEntries(data:Raw) {
  const entries=records(data.entries).map((row):Entry=>{
    if(typeof row.id!=='string'||!row.id||typeof row.title!=='string'||typeof row.text!=='string')throw Error()
    const title=caption(row.title),text=caption(row.text)
    return {id:row.id,title,text,time:when(row.updatedAt),masked:title!==row.title||text!==row.text,
      updatedAt:typeof row.updatedAt==='number'?row.updatedAt:undefined,loading:row.loading==='startup'?'startup':'on_demand'}
  })
  if(new Set(entries.map(e=>e.id)).size!==entries.length)throw Error()
  const plan=data.startup as Partial<Preview>|undefined
  const preview=plan&&Array.isArray(plan.ids)&&plan.ids.every(id=>typeof id==='string')&&typeof plan.budget==='number'?
    {ids:plan.ids,budget:plan.budget,deferred:Number(plan.deferred)||0,omitted:Number(plan.omitted)||0}:undefined
  return {entries,more:data.hasMore===true,preview}
}

export function LiveKnowledge({projectId,selectScope}:{projectId?:string;selectScope:(projectId?:string)=>void}) {
  const [serial,setSerial]=useState(0)
  const scope=projectId?'project:'+projectId:'personal'
  const [text,type]=useState('')
  const [filter,search]=useState('')
  const [index,move]=useState(0)
  const [selected,select]=useState<string>()
  const [opened,reorder]=useState<string[]>([])
  const reader=useRef<HTMLDivElement>(null)
  const positions=useRef(new Map<string,number>())
  const incoming=useRef<string>(undefined)
  const meta=useRead('/memory',readScopes,serial)
  const scopes=meta.result?.scopes??[]
  const current=scopes.find(item=>item.id===scope)
  const query=text.trim()
  useEffect(()=>{
    if(query===filter)return
    const timer=setTimeout(()=>{search(query);move(0)},220)
    return ()=>clearTimeout(timer)
  },[query,filter])
  function changeScope(id:string) {
    if(scope!==id)selectScope(id==='personal'?undefined:id.slice('project:'.length))
  }
  function refresh(){setSerial(n=>n+1)}
  const params=new URLSearchParams({limit:String(size),offset:String(index*size)})
  if(filter)params.set('q',filter)
  const list=useRead(current?'/memory/'+segment(current.id)+'?'+params:null,readEntries,serial)
  const result=filter===query?list.result:undefined
  const tabs=opened.flatMap(id=>result?.entries.find(e=>e.id===id)??[])
  const active=tabs.find(e=>e.id===selected)
  const actions=useKnowledgeActions({current,scope,active,enabled:meta.result?.enabled,preview:result?.preview,
    loaded:result?.entries.filter(item=>result.preview?.ids.includes(item.id))??[],
    sync(id){
      if(id){incoming.current=id;type('');search('');move(0)}
      refresh()
    },
  })
  function loadLabel(entry:Entry) {
    if(meta.result?.enabled===false)return '已暂停'
    if(entry.loading==='on_demand')return '按需读取'
    if(result?.preview&&!result.preview.ids.includes(entry.id))return '启动空间不足，按需读取'
    return '启动加载'
  }
  function open(id:string) {
    reorder(prev=>prev.includes(id)?prev:[...prev,id])
    select(id)
  }
  function close(ids:string[]) {
    const rest=tabs.filter(entry=>!ids.includes(entry.id))
    reorder(rest.map(entry=>entry.id))
    for(const id of ids)positions.current.delete(id)
    if(selected&&ids.includes(selected))select(rest[Math.min(tabs.findIndex(t=>t.id===selected),rest.length-1)]?.id)
  }
  function copyActions(entry:ReturnType<typeof readEntries>['entries'][number]) {
    return [{label:'复制标题',icon:Copy,action:()=>copyText(entry.title)},
      {label:'复制正文',icon:Copy,action:()=>copyText(entry.text)}]
  }
  useLayoutEffect(()=>{
    select(undefined);reorder([]);positions.current.clear()
  },[scope,index,filter])
  useLayoutEffect(()=>{
    if(!result||!incoming.current)return
    if(result.entries.some(e=>e.id===incoming.current))open(incoming.current)
    incoming.current=undefined
  },[result])
  useLayoutEffect(()=>{
    if(reader.current&&active)reader.current.scrollTop=positions.current.get(active.id)??0
  },[active])
  useEffect(()=>{
    if(!active)return
    const handler=(event:KeyboardEvent)=>{
      if(event.key!=='Escape'||event.defaultPrevented||event.isComposing||document.querySelector('dialog[open], [role=menu]'))return
      if(reader.current?.isConnected)select(undefined)
    }
    window.addEventListener('keydown',handler)
    return ()=>window.removeEventListener('keydown',handler)
  },[active])
  const header=<>
    <div className="mod-head knowledge-head"><h1>知识库</h1>{actions.controls}</div>
    {actions.error}
    {!!scopes.length&&<div className="mod-rail memory-filter">
      <label className="mod-search" data-no-context><Search size={15}/>
        <input aria-label="搜索知识条目" placeholder="搜索标题或正文" value={text} maxLength={200}
          onChange={e=>{type(e.target.value);select(undefined)}}
          onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing){search(query);move(0)}}}/>
      </label>
      {text&&<IconButton label="清除搜索" icon={X} size={15} onClick={()=>{type('');search('');move(0)}}/>}
      <Menu label="记忆范围" className="mod-button" filterLabel="搜索项目范围" choices={scopes.map(item=>({
        key:item.id,label:item.name,selected:item.id===scope,icon:item.id==='personal'?BookOpen:FolderClosed,action:()=>changeScope(item.id),
      }))}><span className="truncate">{current?.name??'选择范围'}</span><ChevronDown size={13}/></Menu>
    </div>}
  </>
  const content=<div className="memory-list mod-pad host-memory" key={scope+'-'+index+'-'+filter}>
    {!meta.result?<Notice error={meta.error} retry={refresh}/>:!current?
      <p className="mod-empty" role="status">{scopes.length?'该记忆范围不可用，请切换到其他范围。':'暂无可查看的记忆范围'}</p>:
      !result?<Notice error={list.error} retry={refresh}/>:<>
        {result.entries.map(entry=><button className="mod-row" key={entry.id} aria-pressed={entry.id===selected}
          onClick={()=>open(entry.id)}
          onContextMenu={e=>menuFor(e,[
            {label:'打开知识',icon:BookOpen,action:()=>open(entry.id)},
            ...copyActions(entry),
          ])}>
          <Glyph glyph={scope==='personal'?'compass':'book'}/>
          <span className="mod-row-copy"><b className="truncate">{entry.title}</b><small className="truncate">{entry.text}</small></span>
          <small className="knowledge-state" title={loadLabel(entry)}>{loadLabel(entry)}</small>
          {entry.time&&<time>{entry.time}</time>}<ChevronRight size={15}/>
        </button>)}
        {!result.entries.length&&<p className="mod-empty" role="status">{query?'没有匹配的知识条目':'此范围还没有保存的记忆'}</p>}
        {(index>0||result.more)&&<div className="mod-actions host-paging">
          <IconButton label="上一页" icon={ChevronLeft} disabled={!index} onClick={()=>move(index-1)}/>
          <small>第 {index+1} 页</small>
          <IconButton label="下一页" icon={ChevronRight} disabled={!result.more||index*size>=100000} onClick={()=>move(index+1)}/>
        </div>}
      </>}
  </div>
  const detail=active&&<section className="mod-side memory-sheet" aria-label="知识详情">
    {tabs.length>1&&<PageTabs label="打开的知识" tabs={tabs.map(e=>({id:e.id,title:e.title,icon:BookOpen}))}
      active={active.id} select={select} close={id=>close([id])} closeMany={close} reorder={reorder}
      menu={id=>copyActions(tabs.find(e=>e.id===id)!)}/>}
    <div className="mod-title" onContextMenu={e=>menuFor(e,copyActions(active))}>
      <span className="mod-muted truncate">{current?.name}</span>
      <span className="spacer"/>
      {actions.edit}
      <IconButton label="复制正文" icon={Copy} onClick={()=>copyText(active.text)}/>
      <IconButton label="关闭知识详情" icon={X} onClick={()=>select(undefined)}/>
    </div>
    <div className="mod-scroll" key={active.id} ref={reader} onScroll={e=>positions.current.set(active.id,e.currentTarget.scrollTop)}
      onContextMenu={e=>{if(!window.getSelection()?.toString())menuFor(e,copyActions(active))}}>
      <h2>{active.title}</h2>
      <div className="memory-facts"><span>{loadLabel(active)}</span>{active.time&&<time>{active.time}</time>}</div>
      <div className="memory-body"><MessageText text={active.text}/></div>
    </div>
  </section>
  return <><Workspace split="preview" header={header} panels={[{id:'host-memory',content}]} companion={detail}/>{actions.dialog}</>
}
