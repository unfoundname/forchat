import type { EntryFocus } from '../session/origins'
import { useEffect, useState } from 'react'
import { FolderClosed, MessageSquare, Radar } from 'lucide-react'
import { runs } from '../data/runs'
import { parseProject, projectHash, type ProjectView, type Review } from '../project/changes'
import type { ConversationStore } from '../session/model'
import type { Filter } from '../dispatch/model'
import type { Entry } from '../knowledge/entries'
import { tools, toolRoute, toolHash, workflowRoute, workflowViews, type ToolLocation } from '../workspace/tools'

export type Location = ToolLocation & {
  runId:string; filter:Filter; nodeId?:string; project?:string; issues?:boolean
  issueId?:string; issueRound?:number; issueGroup?:string
  returnList?:{runId:string;filter:Filter;nodeId?:string;project?:string}
  workspace?:ProjectView; sessionId?:string; showResult?:boolean; review?:Review
  focusEntry?:EntryFocus; focusTurnId?:string; citation?:Entry; parentId?:string
}
type Destination = ToolLocation & {
  project?:string; workspace?:ProjectView; sessionId?:string; runId?:string; nodeId?:string; showResult?:boolean
}
type History = {stack:Location[];index:number}
type Page = History & {id:string}
type Book = {pages:Page[];active:string;closed:Page[]}
export const home:Location={runId:runs[0].id,filter:'running'}

export function pageHash(location:Location) {
  if(location.issues)return '#dispatch/issues/'+encodeURIComponent(location.runId)+(location.nodeId?'/'+encodeURIComponent(location.nodeId):'')+
    (location.issueRound?'?round='+location.issueRound:'')
  if(location.tool)return toolHash(location)
  if(location.workspace)return projectHash(location.workspace)
  return location.sessionId?'#session/'+location.sessionId:''
}

export function fromHash(store:ConversationStore,hash=window.location.hash):Location {
  const issue=hash.match(/^#dispatch\/issues(?:\/([\w-]+)(?:\/([\w-]+))?)?(?:\?round=(\d+))?$/)
  if(issue) {
    const run=store.records.find(r=>r.id===issue[1])??store.records.find(r=>r.workers.some(w=>w.error||w.stopped))??store.records[0]
    const worker=run.workers.find(w=>w.id===issue[2])??run.workers.find(w=>w.parent&&(w.stopped||w.error))
    return {...home,runId:run.id,nodeId:worker?.id,issues:true,issueRound:Number(issue[3])||undefined}
  }
  const page=toolRoute(hash)
  if(page)return {...home,...page}
  const workspace=parseProject(hash,store.repositories)
  if(workspace)return {...home,workspace}
  const id=hash.match(/^#session\/([\w-]+)$/)?.[1]
  const session=store.list.find(s=>s.id===id)
  return session?{...home,sessionId:session.id,runId:session.runIds.at(-1)??home.runId}:home
}

function describe(page:Page,store:ConversationStore) {
  const {id}=page
  const view=page.stack[page.index]
  const session=store.list.find(s=>s.id===view.sessionId)
  if(session)return {id,title:session.title,hint:session.project+' / '+session.title,icon:MessageSquare}
  const repo=store.repositories.find(r=>r.id===view.workspace?.id)
  if(repo)return {id,title:repo.project+(view.workspace?.section==='desk'?' · 工作台':view.workspace?.compare?' · 并排验收':''),hint:repo.project+' / '+(view.workspace?.file??repo.path),icon:FolderClosed}
  if(view.issues)return {id,title:'异常定位',hint:'全局调度 / 异常定位',icon:Radar}
  if(view.tool) {
    const {name,icon}=tools[view.tool]
    const title=view.workflowView&&view.workflowView!=='design'?name+' · '+workflowViews[view.workflowView]:name
    return {id,title,icon,hint:title}
  }
  const current=store.records.find(r=>r.id===view.runId)
  return {id,title:'全局调度',hint:current?current.project+' / '+current.title:'全局调度',icon:Radar}
}

const storageKey='workbench.v1.open-pages'
const singlePageKey='workbench.v1.single-page'
const nextId=()=>crypto.getRandomValues(new Uint32Array(3)).join('-')
const pageAt=(location:Location):Page=>({id:nextId(),stack:[location],index:0})

type SavedLocation={hash:string;runId?:string;nodeId?:string;project?:string;all?:boolean}
type SavedPage={id:string;stack:SavedLocation[];index:number}
function saveRoute(view:Location):SavedLocation {
  const {runId,nodeId,project,filter}=view
  const hash=pageHash(view)
  return hash?{hash}:{hash,runId,nodeId,project,all:filter==='all'}
}
function loadRoute(store:ConversationStore,row:SavedLocation) {
  if(!row||typeof row.hash!=='string')return home
  if(row.hash)return fromHash(store,row.hash)
  const run=store.records.find(r=>r.id===row.runId)
  if(!run)return home
  return {...home,runId:run.id,nodeId:run.workers.find(w=>w.id===row.nodeId)?.id,
    project:row.project===run.project?row.project:undefined,filter:row.all?'all' as const:run.status}
}

// Only serialise routes for this window. Review patches, knowledge, and drafts belong to their own stores.
function restore(store:ConversationStore):Book {
  const entry=fromHash(store)
  const first=pageAt(entry)
  if(pageHash(entry)) { first.stack.unshift(home);first.index=1 }
  const fallback:Book={pages:[first],active:first.id,closed:[]}
  try {
    const snapshot=JSON.parse(sessionStorage.getItem(storageKey)??'null')
    if(!Array.isArray(snapshot?.pages)||snapshot.pages.length<2) {
      // Only the identity anchors session previews. A single page still starts from the URL.
      const id=sessionStorage.getItem(singlePageKey)
      if(id&&/^\d+-\d+-\d+$/.test(id))return {pages:[{...first,id}],active:id,closed:[]}
      return fallback
    }
    const pages:Page[]=snapshot.pages.flatMap((row:SavedPage)=>{
      if(!row||typeof row.id!=='string'||!Array.isArray(row.stack)||!row.stack[row.index])return []
      const stack=row.stack.map(item=>loadRoute(store,item))
      if(row.stack[row.index].hash&&!pageHash(stack[row.index]))return []
      return [{id:row.id,stack,index:row.index}]
    })
    const active=pages.find(p=>p.id===snapshot.active)
    if(!active||pageHash(active.stack[active.index])!==pageHash(entry)||new Set(pages.map(p=>p.id)).size!==pages.length)return fallback
    return {pages,active:active.id,closed:[]}
  } catch { return fallback }
}

export function usePages(store:ConversationStore) {
  const [book,write]=useState<Book>(()=>restore(store))
  const {pages,active,closed}=book
  const history=pages.find(p=>p.id===active)!
  const tabs=pages.map(page=>describe(page,store))
  useEffect(()=>{
    try {
      if(pages.length<2) {
        sessionStorage.setItem(singlePageKey,active)
        sessionStorage.removeItem(storageKey)
        return
      }
      sessionStorage.removeItem(singlePageKey)
      const saved=pages.map(({id,stack,index})=>({id,stack:stack.map(saveRoute),index}))
      sessionStorage.setItem(storageKey,JSON.stringify({pages:saved,active}))
    } catch { /* Window restore is optional. */ }
  },[pages,active])
  function setHistory(next:History) {
    write(prev=>({...prev,pages:prev.pages.map(p=>p.id===active?{...p,...next}:p)}))
  }
  function select(id:string) {
    write(prev=>prev.active===id||!prev.pages.some(p=>p.id===id)?prev:{...prev,active:id})
  }
  function insert(page:Page,after?:string) {
    write(prev=>{
      const index=prev.pages.findIndex(p=>p.id===(after??prev.active))+1
      return {...prev,pages:[...prev.pages.slice(0,index),page,...prev.pages.slice(index)],active:page.id}
    })
  }
  function newPage(target:Destination={}) {
    const {sessionId,project,workspace,tool,item,workflowView,definition,comparison,runId,nodeId}=target
    const repo=store.repositories.find(r=>r.project===project)
    const session=store.list.find(s=>s.id===sessionId)
    const flow=tool==='workflows'?workflowRoute(item??'fullstack',workflowView??'design',definition??comparison):undefined
    if(sessionId)insert(pageAt({...home,sessionId,showResult:target.showResult,runId:runId??session?.runIds.at(-1)??home.runId,filter:'all'}))
    else if(repo||workspace)insert(pageAt({...home,workspace:workspace??{id:repo!.id}}))
    else if(tool)insert(pageAt({...home,...(flow??{tool,item})}))
    else insert(pageAt({...home,runId:runId??store.records.find(r=>r.status==='running')?.id??home.runId,nodeId}))
  }
  function duplicate(id:string) {
    const original=pages.find(p=>p.id===id)
    if(original)insert({...original,id:nextId()},id)
  }
  function closeMany(ids:string[]) {
    const removed=new Set(ids)
    write(prev=>{
      const keeping=prev.pages.filter(p=>!removed.has(p.id))
      if(!keeping.length||keeping.length===prev.pages.length)return prev
      const closing=prev.pages.filter(p=>removed.has(p.id))
      const activeIndex=prev.pages.findIndex(p=>p.id===prev.active)
      const neighbour=prev.pages.slice(activeIndex+1).find(p=>!removed.has(p.id))??keeping.at(-1)!
      return {pages:keeping,active:removed.has(prev.active)?neighbour.id:prev.active,
        closed:[...prev.closed,...closing].slice(-16)}
    })
  }
  function reopen() {
    write(prev=>{
      const recent=prev.closed.at(-1)
      return recent?{pages:[...prev.pages,recent],closed:prev.closed.slice(0,-1),active:recent.id}:prev
    })
  }
  function reorder(ids:string[]) {
    write(prev=>{
      const map=new Map(prev.pages.map(p=>[p.id,p]))
      if(ids.length!==map.size||new Set(ids).size!==map.size||ids.some(id=>!map.has(id)))return prev
      return {...prev,pages:ids.map(id=>map.get(id)!)}
    })
  }
  function link(id:string) {
    const page=pages.find(p=>p.id===id)
    const url=new URL(window.location.href)
    url.hash=page?pageHash(page.stack[page.index]):''
    return url.href
  }
  return {history,setHistory,newPage,pageId:active,pages:{
    active,tabs,select,close:(id:string)=>closeMany([id]),closeMany,duplicate,reorder,reopen,canReopen:!!closed.length,link,
  }}
}
