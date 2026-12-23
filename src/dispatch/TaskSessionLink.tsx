import { ArrowUpRight, FileCheck2, MessageSquare, PanelsTopLeft } from 'lucide-react'
import { menuFor } from '../shared/context'
import type { Run } from '../data/runs'
import type { Monitor } from './model'

// This action only opens the conversation. Acceptance stays in the preview.
export function TaskSessionLink({monitor,run,inline=false}:{monitor:Monitor;run:Run;inline?:boolean}) {
  const review=run.status==='review'
  const delivered=run.status==='done'||run.status==='feedback'
  const label=review?'去验收':delivered?'查看交付':'继续对话'
  const Icon=review?FileCheck2:delivered?PanelsTopLeft:MessageSquare
  function newTab() {
    const owner=monitor.store.forRun(run)
    if(owner)monitor.newPage({sessionId:owner.id,runId:run.id,showResult:true})
  }
  return <button className="task-session-link" aria-label={inline?label+' '+run.title:label}
    title={label+' · '+run.title} onClick={e=>e.ctrlKey||e.metaKey?newTab():monitor.discuss(run)}
    onMouseDown={e=>{if(e.button===1)e.preventDefault()}}
    onAuxClick={e=>{if(e.button===1){e.preventDefault();newTab()}}}
    onContextMenu={e=>menuFor(e,[
      {label,icon:Icon,action:()=>monitor.discuss(run)},
      {label:'在新标签页打开',icon:ArrowUpRight,action:newTab},
    ])}><Icon size={15}/><span>{label}</span></button>
}
