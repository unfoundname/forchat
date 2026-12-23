import { lazy, Suspense, useLayoutEffect, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { Menu } from '../shared/ui'
import type { Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import type { FileItem } from './files'
import { FileViewer, type FileAnchor, type FileReveal } from './FileViewer'

const Session=lazy(async()=>({default:(await import('../session/Session')).Session}))

type Props = {
  file:FileItem; blob?:File; active:boolean; expanded:boolean; close:()=>void
  initialReveal?:FileReveal
  onExpandedChange:(value:boolean)=>void
  store:ConversationStore; projectId?:string; sessionId?:string
  openSession:Monitor['openSession']; track:Monitor['select']
}

// A project file has no implied permission to send its bytes. Only the name,
// a deliberate selection, and explicitly attached inputs travel with a message.
export function LinkedViewer({file,blob,active,expanded,close,onExpandedChange,store,projectId,sessionId,openSession,track,initialReveal}:Props) {
  const [quote,setQuote]=useState<{value:string;anchor?:FileAnchor}>()
  const [reveal,locate]=useState<FileReveal & {id:string}>()
  const [attachment,preview]=useState<FileItem>()
  useLayoutEffect(()=>{
    preview(undefined)
    locate(initialReveal&&{...initialReveal,id:file.id})
  },[file.id,initialReveal?.token])
  const scoped=store.list.filter(session=>sessionId?session.id===sessionId:session.projectId===projectId)
  const source=scoped.find(s=>file.runId&&s.runIds.includes(file.runId))??
    scoped.find(s=>store.inbox[s.id]?.some(t=>t.attachments?.some(f=>f.id===file.id)))
  const [target,choose]=useState(scoped[0]?.id)
  const owner=source??scoped.find(s=>s.id===target)??scoped[0]
  const shown=attachment??file
  const available=active&&expanded&&owner
  const open=(id?:string)=>openSession(owner.id,store.records.find(r=>r.id===(id??file.runId)&&owner.runIds.includes(r.id)))
  function expand(value:boolean) {
    if(!value){ preview(undefined);setQuote(undefined) }
    onExpandedChange(value)
  }
  function cite(value:string,anchor?:FileAnchor) {
    setQuote({value,anchor})
    expand(true)
  }
  const destination=!source&&scoped.length>1?<Menu label="选择对话会话" className="agent-destination" align="left"
    choices={scoped.map(s=>({key:s.id,label:s.title,selected:s.id===owner.id,
      action:()=>{choose(s.id);preview(undefined);setQuote({value:''})}}))}>
    <span className="truncate">{owner.title}</span><ChevronDown size={13}/>
  </Menu>:undefined
  return <div className="linked-viewer">
    <FileViewer file={shown} reveal={reveal?.id===shown.id?reveal:undefined} blob={attachment?undefined:blob} active={active} expanded={expanded}
      onExpandedChange={expand} onQuote={owner?cite:undefined} close={attachment?()=>preview(undefined):close}/>
    {available&&<Suspense fallback={null}>
      <Session key={owner.id} session={owner} store={store} pageId={'linked-'+owner.id}
        focusId={file.runId??owner.runIds.at(-1)??''} track={track} consumeParent={()=>{}} openProject={()=>open()}
        floating={{file:shown,selection:quote,destination,consumed:()=>setQuote(undefined),fullConversation:open,
          previewFile:(item,request)=>{
            preview(item.id===file.id?undefined:item)
            locate(request&&{...request,id:item.id})
          },restore:()=>expand(false),closeFile:id=>{if(attachment?.id===id)preview(undefined)}}}/>
    </Suspense>}
  </div>
}
