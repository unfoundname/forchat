import { useState } from 'react'
import { ChevronRight, Copy, Network } from 'lucide-react'
import { copyText, menuFor } from '../shared/context'
import { clock, labels } from '../dispatch/model'
import type { Run } from '../data/runs'
import { Dialog } from '../shared/ui'

export function runStatus(run:Run) {
  if(run.status==='running' && run.phase==='checking') return '机器检查'
  if(run.status==='queued' && run.position) return labels.queued+' 第 '+run.position+' 位'
  return labels[run.status]
}

export function runTime(run:Run) {
  if (run.submittedAt == null) return '示例记录'
  return new Date(run.submittedAt).toLocaleString('zh-CN',{
    month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,
  })
}

export function runLabel(run:Run) {
  const version = run.workflowVersion ? 'v'+run.workflowVersion : '未记录版本'
  return [run.workflow,version,run.project,runTime(run)].join('  ')
}

interface Props {
  runs:Run[]
  version:string
  track:(run:Run)=>void
}

export function VersionRuns({runs,version,track}:Props) {
  const [open,setOpen] = useState(false)
  // The caller scopes records to the selected workflow ID. Do not attribute
  // legacy records without a version to whichever definition is active now.
  const matches = runs.filter(run=>run.workflowVersion===version)
  if (!matches.length) return <span className="version-run-count">0 次本地运行</span>
  const close=()=>setOpen(false)
  return <>
    <button className="version-run-count" aria-label={'查看 v'+version+' 的运行'} onClick={()=>setOpen(true)}
      onContextMenu={e=>menuFor(e,[
        {label:'查看本地运行',icon:Network,action:()=>setOpen(true)},
        {label:'复制运行列表',icon:Copy,action:()=>copyText(matches.map(run=>[run.id,run.title,runLabel(run),runStatus(run)].join('  ')).join('\n'))},
      ])}>
      {matches.length} 次本地运行<ChevronRight size={13}/>
    </button>
    {open && <Dialog label={'v'+version+' 的本地运行'} dismiss={close}>
      <div className="version-run-list">
        {matches.map(run=><button className="mod-row" key={run.id} onClick={()=>{close();track(run)}}
          onContextMenu={e=>menuFor(e,[
            {label:'查看运行拓扑',icon:Network,action:()=>{close();track(run)}},
            {label:'复制运行 ID',icon:Copy,action:()=>copyText(run.id)},
            {label:'复制运行摘要',icon:Copy,action:()=>copyText([run.title,runLabel(run),runStatus(run),clock(run.elapsed)].join('\n'))},
          ])}>
          <span className="mod-row-copy">
            <b className="truncate">{run.title}</b>
            <small>{runLabel(run)}</small>
          </span>
          <small>{runStatus(run)}　{clock(run.elapsed)}</small><ChevronRight size={13}/>
        </button>)}
      </div>
    </Dialog>}
  </>
}

