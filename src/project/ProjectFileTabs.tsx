import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Copy, File, FileAudio, FileCode2, FileImage, FileText, FileVideo, Folder, MessageSquare, Network } from 'lucide-react'
import { LivePage } from '../shared/LivePage'
import { LinkedViewer } from '../files/LinkedViewer'
import { isFolderFileCurrent } from '../files/folderAnchors'
import { linkedFolder, subscribeFolders } from './local'
import { fileKind, type FileItem } from '../files/files'
import { copyText, type ContextAction } from '../shared/context'
import { PageTabs } from '../shared/PageTabs'
import type { ConversationStore } from '../session/model'
import type { Monitor } from '../dispatch/model'

export type Preview = {file:FileItem; blob?:File; source?:string}
export type OpenPreview = (item:Preview,background?:boolean)=>void
export type FileActions = (file:FileItem)=>ContextAction[]
type TabState = { items:Preview[]; recent:string[] }
const empty:TabState = {items:[],recent:[]}
const tabId = (item:Preview) => item.blob ? 'folder/'+item.file.path : 'asset/'+item.file.id
const icons = { text:FileText, image:FileImage, audio:FileAudio, video:FileVideo, pdf:FileText, file:File }
function iconFor(file:FileItem) {
  return /\.(tsx?|[cm]?jsx?|css|py|json|html?|sql)$/i.test(file.name) ? FileCode2 : icons[fileKind(file)]
}

export function pathActions(name:string,path?:string) {
  const items:ContextAction[]=[{label:'复制文件名',icon:Copy,action:()=>copyText(name)}]
  if (path && path!==name) items.push({label:'复制相对路径',icon:Folder,action:()=>copyText(path)})
  return items
}

function focus(old:TabState,id:string):TabState {
  if (!old.items.some(t=>tabId(t)===id)) return old
  return {...old,recent:[id,...old.recent.filter(item=>item!==id)]}
}

function without(old:TabState,ids:string[]):TabState {
  return {items:old.items.filter(item=>!ids.includes(tabId(item))),recent:old.recent.filter(id=>!ids.includes(id))}
}

type Position = {top:number;left:number}
type Options = {
  store:ConversationStore
  projectId:string
  branch:string
  active:boolean
  openSession:Monitor['openSession']
  track:Monitor['select']
}

export function useFileTabs({store,projectId,branch,active,openSession,track}:Options) {
  const [state,setState] = useState<TabState>(empty)
  const [expanded,expand] = useState(false)
  const history = useRef(new Map<string,Position>())
  const closed = useRef<Preview[]>([])
  const [id] = state.recent
  const selected = state.items.find(t=>tabId(t)===id)
  const body = useRef<HTMLDivElement>(null)
  const previousBranch = useRef(branch)
  const binding=useSyncExternalStore(subscribeFolders,()=>linkedFolder({id:projectId}))

  useEffect(()=>{
    if (!active || !selected) expand(false)
  },[active,selected])

  // LivePage preserves open viewers. Also restore reading position when reopening
  // a recently closed item after the asynchronous file load completes.
  useLayoutEffect(()=>{
    const container=body.current
    if (!active || !container || !id) return
    const restore = () => {
      const element = container.querySelector<HTMLElement>('.file-plain,.file-report,.file-photo')
      const position=history.current.get(id)
      if (!element || !position) return false
      element.scrollTo(position.left,position.top)
      return true
    }
    if (restore() || !history.current.has(id)) return
    const observer=new MutationObserver(()=>{ if (restore()) observer.disconnect() })
    observer.observe(container,{childList:true,subtree:true})
    return ()=>observer.disconnect()
  },[id,active])

  const select = (key:string)=>setState(old=>focus(old,key))
  const closeMany = (keys:string[])=>{
    // Keep only a few existing references. A local File is always released on close.
    const reversible=state.items.filter(t=>!t.blob && keys.includes(tabId(t)))
    const recent = [...closed.current, ...reversible]
    closed.current=recent.slice(-8)
    for (const key of keys) if (!closed.current.some(t=>tabId(t)===key)) history.current.delete(key)
    recent.slice(0,-8).forEach(t=>history.current.delete(tabId(t)))
    setState(old=>without(old,keys))
  }
  const close = (key:string)=>closeMany([key])
  const resetFolder = ()=>closeMany(state.items.filter(t=>t.blob).map(tabId))
  useLayoutEffect(()=>{
    if (previousBranch.current !== branch) {
      previousBranch.current=branch
      resetFolder()
    } else {
      const stale=state.items.filter(t=>t.file.folder&&(t.file.folder.projectId!==projectId||!isFolderFileCurrent(t.file)))
      if(stale.length)closeMany(stale.map(tabId))
    }
  },[branch,binding,projectId])
  const open:OpenPreview = (item,background=false) => {
    const key=tabId(item)
    closed.current=closed.current.filter(t=>tabId(t)!==key)
    setState(old=>{
      const exists=old.items.find(tab=>tabId(tab)===key)
      const updated=!exists ? {items:[...old.items,item],recent:[...old.recent,key]} :
        exists.file.id===item.file.id ? old : {...old,items:old.items.map(tab=>tab===exists?item:tab)}
      return background ? updated : focus(updated,key)
    })
  }
  const reorder=(ids:string[])=>setState(old=>{
    const current=new Map(old.items.map(tab=>[tabId(tab),tab]))
    if (current.size!==ids.length || ids.some(key=>!current.has(key))) return old
    return {...old,items:ids.map(key=>current.get(key)!)}
  })

  const actions:FileActions = file=>{
    const choices=pathActions(file.name,file.path)
    const text=file.text
    if (text) choices.push({label:'复制文件内容',icon:Copy,action:()=>copyText(text)})
    const owner=store.list.find(s=>s.projectId===projectId && (
      file.runId ? s.runIds.includes(file.runId) :
        store.inbox[s.id]?.some(t=>t.attachments?.some(f=>f.id===file.id))
    ))
    if (owner) {
      const run=store.records.find(item=>item.id===file.runId)
      choices.push({label:'打开来源会话',icon:MessageSquare,separator:true,
        action:()=>openSession(owner.id,run,file.messageId)})
      if (run && file.workerId && run.workers.some(w=>w.id===file.workerId)) {
        choices.push({label:'定位来源 Worker',icon:Network,action:()=>track(run,file.workerId)})
      }
    }
    return choices
  }

  const tabs=state.items.map(item=>({
    id:tabId(item), title:item.file.name, icon:iconFor(item.file),
    hint:[item.source,item.file.path ?? item.file.name].filter(Boolean).join(' / '),
  }))
  const reuse=(path:string,background:boolean)=>{
    const found=state.items.find(item=>item.blob && item.file.path===path&&isFolderFileCurrent(item.file))
    if (found && !background) select(tabId(found))
    return !!found
  }
  return {selected,open,resetFolder,actions,reuse,
    preview:selected && <div className="project-file-deck" ref={body} onScrollCapture={e=>{
      const scroller=e.target
      if (scroller instanceof HTMLElement && scroller.matches('.file-plain,.file-report,.file-photo')) {
        history.current.set(id,{top:scroller.scrollTop,left:scroller.scrollLeft})
      }
    }}>
      <PageTabs label="项目文件标签" className="project-file-tabs" tabs={tabs} active={id}
        select={select} close={close} reorder={reorder} closeMany={closeMany}
        reopen={closed.current.length ? ()=>{
          const item=closed.current.at(-1)
          if (item) open(item)
        } : undefined}
        menu={key=>{
          const item=state.items.find(tab=>tabId(tab)===key)
          return item ? actions(item.file) : []
        }}/>
      {state.items.map(item=>{
        const key=tabId(item)
        const visible=key===id
        return <LivePage key={key} active={visible}>
          <LinkedViewer key={item.file.id} file={item.file} blob={item.blob} close={()=>close(key)}
            store={store} projectId={projectId} openSession={openSession} track={track}
            active={active&&visible} expanded={visible&&expanded} onExpandedChange={expand}/>
        </LivePage>
      })}
    </div>,
  }
}

