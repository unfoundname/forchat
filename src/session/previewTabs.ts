import type { FileReveal } from '../files/fileAnchors'
import { useLayoutEffect, useState } from 'react'
import { FileDiff, FileText, Globe2, PanelsTopLeft } from 'lucide-react'
import type { Run } from '../data/runs'
import type { FileItem } from '../files/files'
import { cite, type Review } from '../project/changes'
import { sampleOf } from '../data/sessionSamples'
import type { PageTab } from '../shared/PageTabs'
import type { Destination } from './Browser'
import { destinations } from './Artifact'

export type PreviewPage = {id:string;runId?:string} & (
  | {kind:'browser';runId:string;path?:string;title?:string}
  | {kind:'file';file:FileItem}
  | {kind:'diff';review:Review;runId:string}
  | {kind:'home'}
)
interface Desk {pages:PreviewPage[];active:string;closed:PreviewPage[];collapsed:boolean;visited?:string[]}
const browser=(runId:string):PreviewPage=>({kind:'browser',runId,id:'preview-'+runId})
const diff=(review:Review):PreviewPage=>({kind:'diff',review,runId:review.patch.runId,id:'diff-'+review.patch.runId+'-'+cite(review)})
const home=(runId?:string):PreviewPage=>({id:crypto.randomUUID(),kind:'home',runId})
// Session navigation keeps a small in-memory list. File contents are never serialized into the tab state.
const recent=new Map<string,Desk & {focusId?:string}>()
const savedKey=(id:string)=>'workbench.v1.preview-tabs.'+id
type SavedTab={id:string;runId?:string;path?:string;fileId?:string}
type FileResolver=(id:string)=>FileItem|undefined

// Persist references only. A title may be taken verbatim from a user request,
// so reconstruct it from the current run rather than saving a second copy.
function saveDesk(key:string,state:Desk) {
  const pages:SavedTab[]=[]
  for(const page of state.pages) {
    if(page.kind==='browser')pages.push({id:page.id,runId:page.runId,path:page.path})
    if(page.kind==='file')pages.push({id:page.id,runId:page.runId,fileId:page.file.id})
  }
  try {
    if(!pages.length) { sessionStorage.removeItem(savedKey(key)); return }
    const active=pages.some(p=>p.id===state.active)?state.active:pages.at(-1)!.id
    sessionStorage.setItem(savedKey(key),JSON.stringify({pages,active,collapsed:state.collapsed}))
  } catch { /* Private browsing may disable window storage. */ }
}

function readDesk(key:string,runs:Run[],resolveFile?:FileResolver):Desk|undefined {
  try {
    const saved=JSON.parse(sessionStorage.getItem(savedKey(key))??'null')
    if(!Array.isArray(saved?.pages))return
    const pages:PreviewPage[]=[]
    const seen=new Set<string>()
    for(const row of saved.pages as SavedTab[]) {
      if(!row||typeof row.id!=='string'||seen.has(row.id))continue
      const run=runs.find(r=>r.id===row.runId)
      if(row.runId&&!run)continue
      if(typeof row.fileId==='string' && row.id==='file-'+row.fileId) {
        const file=resolveFile?.(row.fileId)
        if(!file||file.id!==row.fileId||file.runId&&!runs.some(r=>r.id===file.runId))continue
        pages.push({kind:'file',id:row.id,file,runId:file.runId??run?.id})
      } else {
        if(!run || (row.id!=='preview-'+run.id&&!/^[a-f0-9-]{36}$/i.test(row.id)))continue
        const routes=destinations(run)
        const page=row.path===undefined?routes[0]:routes.find(p=>p.path===row.path)
        if(!page)continue
        pages.push({kind:'browser',id:row.id,runId:run.id,path:page.path,title:page.title})
      }
      seen.add(row.id)
    }
    if(!pages.length)return
    return {pages,active:seen.has(saved.active)?saved.active:pages.at(-1)!.id,closed:[],collapsed:saved.collapsed===true}
  } catch { return }
}

function focus(state:Desk,id:string) {
  const visited=[...new Set([id,state.active,...state.visited??[]])].filter(key=>state.pages.some(p=>p.id===key))
  return {...state,active:id,collapsed:false,visited}
}

function put(state:Desk,page:PreviewPage):Desk {
  const index=state.pages.findIndex(p=>p.id===page.id)
  const current=state.pages.find(p=>p.id===state.active)
  const pages=state.pages.slice()
  if(index>=0) {
    pages[index]=page.kind==='browser'?pages[index]:page
    if(current?.kind==='home'&&page.kind!=='home')pages.splice(pages.indexOf(current),1)
  }
  else if(current?.kind==='home' && page.kind!=='home') pages.splice(pages.indexOf(current),1,page)
  else pages.push(page)
  return focus({...state,pages,closed:state.closed.filter(p=>p.id!==page.id)},page.id)
}

export function describePage(page:PreviewPage,runs:Run[]):PageTab {
  const {id}=page
  if(page.kind==='home')return {id,title:'新标签页',icon:PanelsTopLeft}
  if(page.kind==='file')return {id,title:page.file.name,icon:FileText,hint:page.file.path??page.file.name}
  if(page.kind==='diff')return {id,title:page.review.patch.path.split('/').pop()!,icon:FileDiff,hint:cite(page.review)}
  const run=runs.find(r=>r.id===page.runId)
  const title=page.title??(run?sampleOf(run).artifactTitle:'交付预览')
  return {id,title,icon:page.path?.startsWith('/document')?FileText:Globe2,
    hint:[run?.title,title].filter(Boolean).join(' / ')}
}

export function usePreviewTabs(sessionId:string,runs:Run[],initial:Run|undefined,review:Review|undefined,
    showPreview:boolean,explicit:boolean,resolveFile?:FileResolver) {
  const [state,set]=useState<Desk>(()=>{
    const memory=recent.get(sessionId)
    const cached=memory??readDesk(sessionId,runs,resolveFile)
    const restored=cached?.pages.filter(t=>!t.runId||runs.some(r=>r.id===t.runId))??[]
    const fresh:Desk={pages:restored,active:cached?.active??'',closed:cached?.closed??[],collapsed:!showPreview,visited:cached?.visited}
    if(review)return put(fresh,diff(review))
    if(restored.some(p=>p.id===fresh.active)&&!explicit&&(!memory||memory.focusId===initial?.id)){
      return {...fresh,collapsed:!showPreview||!!cached?.collapsed}
    }
    if(initial)return {...put(fresh,browser(initial.id)),collapsed:!explicit&&!showPreview}
    return fresh
  })
  const [expanded,expand]=useState(false)
  const [picking,pick]=useState(false)
  const [chat,showChat]=useState(false)
  const active=state.pages.find(p=>p.id===state.active)
  const current=runs.find(r=>r.id===active?.runId)??initial??runs.at(-1)
  const file=active?.kind==='diff'?active.review:undefined
  const asset=active?.kind==='file'?active.file:undefined
  useLayoutEffect(()=>{
    recent.delete(sessionId)
    recent.set(sessionId,{...state,focusId:initial?.id})
    saveDesk(sessionId,state)
    if(recent.size>24)recent.delete(recent.keys().next().value!)
  },[state,sessionId,initial?.id])
  function maximize(value:boolean) {
    pick(false)
    expand(value)
    showChat(false)
  }
  function launch(page:PreviewPage) {
    pick(false)
    set(s=>put(s,page))
  }
  const [reveal,setReveal]=useState<FileReveal & {id:string}>()
  function viewFile(item:FileItem,request?:FileReveal) {
    setReveal(request&&{...request,id:item.id})
    launch({kind:'file',file:item,runId:item.runId??current?.id,id:'file-'+item.id})
  }
  function select(id:string) {
    pick(false)
    set(s=>focus(s,id))
  }
  function add() { launch(home(current?.id)) }
  function route(runId:string,path:string) {
    launch({id:crypto.randomUUID(),kind:'browser',runId,path})
  }
  function reorder(ids:string[]) {
    set(s=>({...s,pages:ids.flatMap(id=>s.pages.find(t=>t.id===id)??[])}))
  }
  function update(id:string,location:Destination) {
    set(s=>{
      const page=s.pages.find(p=>p.id===id)
      if(page?.kind!=='browser'||page.path===location.path&&page.title===location.title)return s
      return {...s,pages:s.pages.map(p=>p===page?{...page,path:location.path,title:location.title}:p)}
    })
  }
  function closeMany(ids:string[],discard=false) {
    pick(false)
    if(state.pages.every(p=>ids.includes(p.id)))maximize(false)
    set(s=>{
      const removed=s.pages.filter(p=>ids.includes(p.id))
      const pages=s.pages.filter(p=>!ids.includes(p.id))
      const closed=discard?s.closed.filter(t=>!ids.includes(t.id)):
        [...removed.filter(t=>t.kind!=='home'),...s.closed].slice(0,8)
      const visited=s.visited?.filter(id=>pages.some(t=>t.id===id))
      const neighbor=visited?.[0]??pages[Math.min(s.pages.findIndex(p=>p.id===s.active),pages.length-1)]?.id
      return {pages,closed,visited,active:ids.includes(s.active)?neighbor??'':s.active,collapsed:!pages.length}
    })
  }
  function hide() {
    maximize(false)
    set(s=>({...s,collapsed:true}))
  }
  function close(id:string) {closeMany([id])}
  function closeContent(id:string) {
    if(state.pages.length===1 && active?.kind==='browser')hide()
    else close(id)
  }
  function openRun(id:string) {launch(browser(id))}
  function openDiff(value:Review) {launch(diff(value))}
  function onSent(files:FileItem[]) {
    set(s=>({...s,pages:s.pages.map(p=>{
      const item=p.kind==='file'&&files.find(f=>f.id===p.file.id)
      return item?{...p,kind:'file',file:item,runId:item.runId??p.runId}:p
    })}))
  }
  function removeFile(id:string) {closeMany(['file-'+id],true)}
  return { ...state,current,asset,file,activeTab:active,expanded,picking,chat,maximize,pick,showChat,
    openRun,openDiff,viewFile,reveal,onSent,removeFile,select,add,reorder,launch,route,update,closeMany,closeContent,close,hide }
}
export type PreviewTabs=ReturnType<typeof usePreviewTabs>

