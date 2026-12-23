import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { ArrowUpRight, MessageCircle, Minimize2, SquareDashedMousePointer, X } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { copyText, menuFor } from '../shared/context'
import { labels } from '../dispatch/model'
import type { Turn } from './model'
import type { Run } from '../data/runs'
import type { PreviewTabs } from './previewTabs'
import type { useAttachments } from './AttachmentInput'

export function AgentDock({desk,children,latest,runs,input,hasDraft,sessionName,openConversation}:{
  desk:PreviewTabs;children:ReactNode;latest?:Turn;runs:Run[];input:ReturnType<typeof useAttachments>;hasDraft:boolean
  sessionName:ReactNode;openConversation:()=>void
}) {
  const host=useRef<HTMLDivElement>(null)
  const {chat,showChat,picking}=desk
  const visible=chat&&!picking
  const latestRun=latest?.runId?runs.find(r=>r.id===latest.runId):undefined
  const response=latest?.answer??(latestRun?
    (latestRun.error??latestRun.workers[0].action):latest?.prepared?'已记入需求提议，可回到会话调整':'')
  useLayoutEffect(()=>{
    if(visible)host.current?.querySelector('textarea')?.focus({preventScroll:true})
    function escape(e:KeyboardEvent) {
      if(e.key!=='Escape'||!visible||!host.current?.offsetWidth||document.querySelector('[role=menu], dialog[open],.browser-routes'))return
      e.preventDefault()
      e.stopImmediatePropagation()
      showChat(false)
    }
    window.addEventListener('keydown',escape,true)
    return ()=>window.removeEventListener('keydown',escape,true)
  },[visible,showChat])
  function inspect() {
    showChat(false)
    if(desk.activeTab?.kind==='file')window.dispatchEvent(new Event('workbench-select-element'))
    else desk.pick(true)
  }
  return <div ref={host} className="agent-dock" data-open={visible} hidden={picking} {...input.handlers}>
    {input.hint}
    {!visible?<div className="agent-pill" onContextMenu={e=>menuFor(e,[
      {label:'与 Agent 对话',icon:MessageCircle,action:()=>showChat(true)},
      {label:'返回分栏',icon:Minimize2,action:()=>desk.maximize(false)},
    ])}>
      <button className="agent-open" aria-label="与 Agent 对话" onClick={()=>showChat(true)}>
        <MessageCircle size={17}/>{hasDraft?'继续输入':'与 Agent 对话'}</button>
      {(desk.activeTab?.kind==='browser'||desk.asset)&&<button className={'dock-inspect'+(desk.asset?' file-inspect':'')}
        aria-label="选取页面元素" title="选取页面元素" onClick={inspect}><SquareDashedMousePointer size={17}/></button>}
    </div>:<div className="agent-popover" role="region" aria-label="浮动对话">
      <header><MessageCircle size={15}/><b>Agent</b><span className="agent-session truncate">{sessionName}</span>
        <span className="spacer"/>
        <button className="agent-return" onClick={openConversation}>完整会话<ArrowUpRight size={13}/></button>
        <IconButton icon={X} label="收起浮动对话" size={14} onClick={()=>showChat(false)}/>
      </header>
      {response&&<div className="agent-response" role="status" onContextMenu={e=>menuFor(e,[
        {label:'复制回复',action:()=>void copyText(response)},
        {label:'显示完整会话',icon:ArrowUpRight,action:openConversation},
      ])}>
        {latestRun&&<button className="truncate" onClick={()=>desk.openRun(latestRun.id)}>
          {labels[latestRun.status]} · {latestRun.title}<ArrowUpRight size={13}/>
        </button>}
        <p>{response}</p>
      </div>}
      {children}
    </div>}
  </div>
}

