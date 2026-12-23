import { useEffect, useState } from 'react'
import { Copy, FileText, ListChecks } from 'lucide-react'
import { PageTabs } from '../shared/PageTabs'
import { copyText } from '../shared/context'
import type { Monitor } from './model'
import type { ConversationStore } from '../session/model'
import type { FileItem } from '../files/files'
import { LinkedViewer } from '../files/LinkedViewer'
import { Details } from './Details'

const details = 'details'
type Tab = {id:string; file?:FileItem}

export function WorkerInspector({monitor,store}:{monitor:Monitor;store:ConversationStore}) {
  const [tabs,setTabs]=useState<Tab[]>([{id:details}])
  const [active,select]=useState(details)
  const [expanded,expand]=useState(false)
  const [closed,remember]=useState<FileItem>()
  function open(file:FileItem) {
    const id='file-'+file.id
    if(closed?.id===file.id) remember(undefined)
    setTabs(old=>old.some(tab=>tab.id===id) ? old : [...old,{id,file}])
    select(id)
  }
  function closeMany(ids:string[]) {
    const last=tabs.find(tab=>tab.id===active && ids.includes(active)) ?? tabs.find(tab=>ids.includes(tab.id))
    if(last?.file) remember(last.file)
    const remaining=tabs.filter(tab=>!tab.file || !ids.includes(tab.id))
    if (!remaining.some(tab=>tab.id===active)) {
      const index=tabs.findIndex(tab=>tab.id===active)
      select(remaining[Math.min(index,remaining.length-1)].id)
      expand(false)
    }
    setTabs(remaining)
  }
  const close=(id:string)=>closeMany([id])
  useEffect(()=>{
    if(active!==details || tabs.length===1)return
    const key=(e:KeyboardEvent)=>{
      if(e.key==='Escape' && !document.querySelector('dialog[open],[role=menu]'))monitor.inspect()
    }
    document.addEventListener('keydown',key)
    return ()=>document.removeEventListener('keydown',key)
  },[active,tabs.length,monitor])
  return <div className="worker-inspector">
    {tabs.length>1 && !expanded && <PageTabs label="Worker 文件标签" active={active}
      tabs={tabs.map(({id,file})=>file
        ? {id,title:file.name,icon:FileText,hint:file.path||file.name}
        : {id,title:'需求详情',icon:ListChecks,pinned:true})}
      select={select} close={close} closeMany={closeMany}
      reopen={closed?()=>open(closed):undefined}
      reorder={ids=>setTabs(ids.map(id=>tabs.find(tab=>tab.id===id)!))}
      menu={id=>{
        const file=tabs.find(tab=>tab.id===id)?.file
        if(!file)return active===details?[]:[{label:'查看需求详情',icon:ListChecks,action:()=>select(details)}]
        return [
          {label:'复制文件名',icon:Copy,action:()=>copyText(file.name)},
          ...(file.path?[{label:'复制文件路径',icon:Copy,action:()=>copyText(file.path!)}]:[]),
        ]
      }}/>
    }
    <div hidden={active!==details} className="worker-page">
      <Details monitor={monitor} store={monitor.store} openFile={open}/>
    </div>
    {tabs.map(({id,file})=>file && <div key={id} hidden={active!==id} className="worker-page">
      <LinkedViewer file={file} active={active===id} expanded={active===id && expanded}
        store={store} sessionId={store.forRun(monitor.run)?.id} openSession={monitor.openSession} track={monitor.select}
        onExpandedChange={expand} close={()=>close(id)}/>
    </div>)}
  </div>
}

