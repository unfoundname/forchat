import {useEffect,useState} from 'react'
import {BookOpen,FolderClosed,MessageSquare,Puzzle,Radar,Workflow} from 'lucide-react'
import type {HostFile,HostRun, Inventory,RunView} from './types'

export type Route={
  page:'dispatch'|'session'|'project'|'workflows'|'plugins'|'knowledge'
  project?:string;session?:string;workflow?:string;view?:string;plugin?:string
  terminal?:string;worker?:string;diagnostics?:boolean
  sourceFile?:HostFile;sourceDirectory?:string[]
  run?:string;surface?:RunView|'versions'|'requirements'|'git'|'files'|'remote'|'browser'|'terminal'|'processes'|'editor';message?:string
}
const dispatch:Route={page:'dispatch'}
type Tab={id:string;stack:Route[];index:number}
const tab=(route:Route):Tab=>({id:crypto.randomUUID(),stack:[route],index:0})
const current=(t:Tab)=>t.stack[t.index]
const icons={dispatch:Radar,session:MessageSquare,project:FolderClosed,workflows:Workflow,plugins:Puzzle,knowledge:BookOpen}
const labels={dispatch:'全局调度',session:'会话',project:'项目',workflows:'工作流',plugins:'插件',knowledge:'知识库'}
function initial():Route {
  const params=new URLSearchParams(location.search)
  const read=(key:string)=>params.get(key)?.trim()||undefined
  const page=read('page')?.toLowerCase(),project=read('project'),workflow=read('workflow'),plugin=read('plugin')
  if(plugin||page==='plugin'||page==='plugins')return {page:'plugins',plugin}
  if(page==='knowledge'||page==='memory')return {page:'knowledge',project}
  if(workflow||page&&['workflow','workflows','workers','compare','analysis','design'].includes(page))
    return {page:'workflows',workflow,view:page==='analysis'?'compare':page}
  if(project&&page!=='dispatch'&&page!=='dashboard') {
    const run=read('run')
    const surface=page==='terminal'||page==='processes'||page==='editor'?page:page==='versions'?'versions':page==='delivery'||page==='artifacts'?'delivery':
      page==='requirements'?'requirements':page==='git'?'git':page==='files'?'files':page==='remote'?'remote':page==='browser'?'browser':run?'graph':undefined
    return {page:page==='project'||page==='overview'?'project':'session',project,session:read('session'),run,worker:run?read('worker'):undefined,surface,diagnostics:page==='diagnostics'&&!!run||undefined}
  }
  return dispatch
}
function urlFor(route:Route) {
  const url=new URL(location.href)
  for(const key of ['page','plugin','workflow','project','session','run','worker'])url.searchParams.delete(key)
  const page=route.diagnostics?'diagnostics':route.page==='workflows'?route.view||'workflows':route.surface||route.page
  if(page!=='dispatch')url.searchParams.set('page',page)
  for(const k of ['project','session','run','worker','workflow','plugin'] as const)if(route[k])url.searchParams.set(k,route[k]!)
  return url.href
}
function describe(route:Route,data?:Inventory) {
  const p=data?.projects.find(p=>p.id===route.project)
  const s=p?.sessions.find(s=>s.id===route.session)
  const title=s?.title??p?.name??labels[route.page]
  return {title,hint:s?p?.name+' / '+title:title,icon:icons[route.page]}
}
export function useNavigation(data?:Inventory) {
  const [book,change]=useState(()=>{
    const first=tab(initial())
    return {pages:[first],active:first.id,closed:[] as Tab[]}
  })
  const here=book.pages.find(t=>t.id===book.active)!
  const route=current(here)
  const items=book.pages.map(t=>({id:t.id,...describe(current(t),data)}))
  const title=describe(route,data).title
  useEffect(()=>{
    const url=urlFor(route)
    if(location.href!==url)window.history.replaceState(null,'',url)
    document.title=title
  },[route,title])
  function visit(next:Route,extra=false) {
    if(extra)return append(tab(next))
    change(b=>({...b,pages:b.pages.map(t=>{
      if(t.id!==b.active)return t
      if(JSON.stringify(current(t))===JSON.stringify(next))
        return next.surface?{...t,stack:t.stack.map((r,i)=>i===t.index?next:r)}:t
      const stack=[...t.stack.slice(Math.max(0,t.index-46),t.index+1),next]
      return {...t,stack,index:stack.length-1}
    })}))
  }
  function append(next:Tab) {
    change(b=>({...b,pages:[...b.pages,next],active:next.id}))
  }
  function shift(delta:number) {
    change(b=>({...b,pages:b.pages.map(t=>t.id===b.active?{...t,index:Math.max(0,Math.min(t.stack.length-1,t.index+delta))}:t)}))
  }
  function closeMany(ids:string[]) {
    change(b=>{
      const pages=b.pages.filter(t=>!ids.includes(t.id))
      if(!pages.length)return b
      const closed=[...b.closed,...b.pages.filter(t=>ids.includes(t.id))].slice(-10)
      const i=b.pages.findIndex(t=>t.id===b.active)
      return {pages,closed,active:ids.includes(b.active)?(pages[i]??pages.at(-1)!).id:b.active}
    })
  }
  return {route,visit,back:here.index?()=>shift(-1):undefined,forward:here.index+1<here.stack.length?()=>shift(1):undefined,
    session:(project:string,session:string,run?:HostRun,surface?:RunView)=>visit({
      page:'session',project,session,run:run?.id,surface:run?surface??'graph':undefined,
      message:run?.sourceSessionId===session?run.sourceMessageId:undefined,
    }),
    project:(project:string)=>visit({page:'project',project}),
    newPage:()=>append(tab(dispatch)),
    pages:{tabs:items,active:book.active,canReopen:book.closed.length>0,closeMany,close:(id:string)=>closeMany([id]),
      select:(id:string)=>change(b=>b.pages.some(t=>t.id===id)?{...b,active:id}:b),
      duplicate:(id:string)=>{const src=book.pages.find(t=>t.id===id);if(src)append({...src,id:crypto.randomUUID()})},
      reopen:()=>change(b=>{
        const last=b.closed.at(-1)
        return last?{pages:[...b.pages,last],active:last.id,closed:b.closed.slice(0,-1)}:b
      }),
      reorder:(ids:string[])=>change(b=>({...b,pages:ids.flatMap(id=>b.pages.find(t=>t.id===id)??[])})),
      link:(id:string)=>urlFor(current(book.pages.find(t=>t.id===id)??here)),
    }}
}
export type Navigation=ReturnType<typeof useNavigation>
