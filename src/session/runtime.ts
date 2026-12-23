import type { Evidence, Run, RunEvent, Worker } from '../data/runs'
import { durationSeconds, progress } from './execution'

export type Command='pause'|'resume'|'message'|'stop'|'stop-worker'|'replace-worker'

export const observing=(run:Run)=>run.submittedAt!=null&&['running','paused','queued','failed','stopped'].includes(run.status)
export const canRetry=(run:Run)=>run.submittedAt!=null && !run.retriedBy && (run.status==='failed'||run.status==='stopped')

// Build the duplicate-name index once per immutable list, not once per choice.
const labelsByList=new WeakMap<Run[],Map<string,string>>()
export function runChoice(run:Run,records:Run[]) {
  let labels=labelsByList.get(records)
  if(!labels) {
    labels=new Map()
    const titles=new Map<string,Map<string,Run[]>>()
    for(const item of records) {
      const projects=titles.get(item.title)??new Map<string,Run[]>()
      const project=projects.get(item.project)??[]
      project.push(item)
      projects.set(item.project,project)
      titles.set(item.title,projects)
    }
    for(const [title,projects] of titles) for(const [name,group] of projects) {
      if(group.length===1&&projects.size===1)continue
      group.sort((a,b)=>(a.submittedAt??0)-(b.submittedAt??0))
      group.forEach((r,i)=>labels!.set(r.id,(projects.size>1?name+' · ':'')+
        (group.length>1?'第 '+(i+1)+' 次 · ':'')+title))
    }
    labelsByList.set(records,labels)
  }
  return labels.get(run.id)??run.title
}

function checksFor(workers:Worker[],ready:boolean):Evidence[] {
  const root=workers[0]
  const blocked=workers.filter(w=>w.stopped||w.error)
  const tasks=workers.filter(w=>w.parent&&!w.auxiliary)
  const receipts=tasks.filter(w=>w.state==='done'&&!w.stopped&&!w.error)
  const reviewers=workers.filter(w=>w.auxiliary)
  const checks:Evidence[]=[{
    label:'派工记录',status:root?.instruction.trim()?'pass':'fail',
    detail:'已记录主控收到的需求和本轮验收条件',workerId:root?.id,
  }]
  if(tasks.length)checks.push({
    label:'子项交付',status:ready ? receipts.length===tasks.length?'pass':'fail':'pending',
    detail:receipts.length+' / '+tasks.length+' 个执行子项已返回记录',
  })
  if(reviewers.length)checks.push({
    label:'独立验收',status:ready?reviewers.every(w=>w.state==='done'&&!w.stopped)?'pass':'fail':'pending',
    detail:ready?'按本轮独立验收实例的记录核对':'等待独立验收实例返回',workerId:reviewers[0].id,
  })
  checks.push({label:'主控汇总',status:!ready?'pending':blocked.length?'fail':'pass',
    detail:blocked.length?blocked.map(w=>w.name+' · '+w.task+' · '+(w.error||'已停止，缺少交付记录')).join('、'):
      ready?'派工和交付记录齐全':'等待本轮汇总',workerId:blocked[0]?.id??root.id})
  return checks
}

// The UI can intentionally hold a snapshot, and the next queue slot can
// become active in between two timer ticks. Never reinterpret an old action.
export function checkCommandTarget(requested:Run,current:Run,workerId?:string) {
  if(requested.status!==current.status) {
    if(requested.status==='queued'&&current.status==='running')
      throw new Error('任务已开始执行，未撤回排队。如需结束，请使用停止运行。')
    if(current.status==='review')throw new Error('运行已结束，正在等待验收。本次操作未执行。')
    throw new Error('运行状态已变化，本次操作未执行。请刷新后重试。')
  }
  if(workerId===undefined)return
  const previous=requested.workers.find(w=>w.id===workerId)
  const latest=current.workers.find(w=>w.id===workerId)
  if(!previous||!latest||(previous.delivery??1)!==(latest.delivery??1)||!!previous.stopped!==!!latest.stopped)
    throw new Error('此工作实例已停止或被替换，本次操作未执行。请刷新实例记录后重试。')
}

export function applyCommand(raw:Run,view:Run,kind:Command,now:number,workerId?:string,text?:string):Run {
  if(raw.submittedAt==null || !['running','paused','queued'].includes(view.status))
    throw new Error('运行状态已变化，请检查当前结果。')
  const next={...raw}
  const event:RunEvent={at:now,kind,text:''}
  if(kind==='stop') {
    event.text=view.status==='queued'?'已撤回排队任务':'已停止本轮执行'
    if(view.status==='queued')next.queuedBehind=view.queuedBehind
    next.endedAt=now
    next.status='stopped'
  } else if(view.status==='queued') throw new Error('排队中的任务尚未开工。')
  else if(kind==='pause'&&view.status==='running') {
    next.pausedAt=now
    event.text='暂停执行'
  } else if(kind==='resume'&&view.status==='paused'&&raw.pausedAt!==undefined) {
    next.pausedMs=(raw.pausedMs??0)+Math.max(0,now-raw.pausedAt)
    next.pausedAt=undefined
    event.text='恢复执行'
  } else if(kind==='message'&&text?.trim()) {
    event.text=text.trim()
  } else if(kind==='replace-worker'||kind==='stop-worker') {
    const worker=view.workers.find(w=>w.id===workerId)
    if(!worker?.parent || worker.state==='done' || (kind==='stop-worker'&&worker.stopped))
      throw new Error('该实例已结束或不允许执行此操作。')
    const stop=kind==='stop-worker'
    event.workerId=worker.id
    event.delivery=(worker.delivery??1)+(stop?0:1)
    if(!stop&&(worker.error||worker.stopped))event.previousError=worker.error||'子任务已停止'
    event.text=stop?'已停止子任务，等待替换或在机器检查时报告缺失':'已交给同定义的新实例接续，保留原任务和输入'
    next.workers=raw.workers.map(w=>w.id===workerId?{...w,stopped:stop,
      error:stop?'实例已停止，未返回交付记录':undefined,delivery:event.delivery}:w)
  } else throw new Error('操作与当前运行状态不匹配。')
  next.events=[...raw.events??[],event]
  return next
}

function materialize(raw:Run,startedAt:number,now:number):Run {
  const events:RunEvent[]=[...raw.events??[]]
  if(startedAt>raw.submittedAt!)events.push({at:raw.submittedAt!,kind:'queued',text:'等待同项目上一轮结束'})
  events.push({at:startedAt,kind:'start',text:'开始执行 · '+raw.workflow})
  const paused=raw.pausedAt!=null
  const elapsedMs=Math.max(0,(raw.pausedAt??now)-startedAt-(raw.pausedMs??0))
  const current=progress(raw,raw.submittedAt!+elapsedMs)
  const finished=current.status==='review'
  const duration=durationSeconds(raw)
  const checking=current.elapsed>=duration-4
  const workers=current.workers.map(w=>w.stopped||w.error?
    {...w,state:'waiting' as const,action:w.stopped?'已停止，尚未交付':'执行异常，尚未交付'}:
    paused&&w.state==='running'?{...w,state:'waiting' as const,action:'已暂停 · '+w.action}:w)
  const checks=checksFor(workers,finished)
  const error=checks.find(c=>c.status==='fail'&&c.workerId)?.detail??checks.find(c=>c.status==='fail')?.detail
  const failed=finished&&!!error
  const endedAt=finished?startedAt+(raw.pausedMs??0)+duration*1000:undefined
  if(checking) {
    events.push({kind:'check',at:Math.min(now,startedAt+(raw.pausedMs??0)+(duration-4)*1000),text:'开始核对派工和交付记录'})
  }
  if(endedAt)events.push({at:endedAt,kind:failed?'failure':'pass',text:error??'机器检查通过，等待人工验收'})
  if(failed)workers[0]={...workers[0],action:'机器检查未通过',error}
  const supplement=events.filter(e=>e.kind==='message').map(e=>e.text)
  const sample=current.sample&&supplement.length?{...current.sample,paragraphs:[
    ...current.sample.paragraphs,{title:'执行中追加的指令',text:supplement.join('\n')},
  ]}:current.sample
  return {...current,startedAt,workers,checks,sample,events:events.sort((a,b)=>a.at-b.at),
    status:failed?'failed':paused?'paused':current.status,phase:checking&&!finished?'checking':undefined,
    error,endedAt,deliveredAt:failed?undefined:endedAt}
}

// Commands replace the immutable input. Even when it hasn't changed, the
// preceding run may have moved its start time or queue position.
const projections=new WeakMap<Run,Run>()

// Rebuild the slots even on cache hits: each end time determines who starts next.
export function scheduled(raw:Run[],now:number):Run[] {
  const order=[...raw].sort((a,b)=>a.submittedAt!-b.submittedAt!)
  const slots=new Map<string,{at:number;active?:string;waiting:number}>()
  const views=order.map((run):Run=>{
    const key=run.projectId??run.project
    const slot=slots.get(key)??{at:0,waiting:0}
    const previous=projections.get(run)
    if(run.status==='stopped') {
      const ended=run.endedAt??run.submittedAt!
      const startedAt=Math.max(slot.at,run.submittedAt!)
      const cancelled=slot.active || startedAt>ended || run.queuedBehind
      slot.at=Math.max(slot.at,ended)
      slots.set(key,slot)
      if(previous && previous.startedAt===(cancelled?undefined:startedAt))return previous
      const stopped=cancelled?run:materialize({...run,status:'running'},startedAt,ended)
      const result:Run={...stopped,startedAt:cancelled?undefined:startedAt,endedAt:ended,status:'stopped',phase:undefined,deliveredAt:undefined,queuedBehind:undefined,
        workers:stopped.workers.map(w=>w.state==='done'&&w.parent?w:
          {...w,state:'waiting',action:'已停止',stopped:true})}
      projections.set(run,result)
      return result
    }
    if(slot.active) {
      slot.waiting++
      if(previous?.status==='queued' && previous.position===slot.waiting && previous.queuedBehind===slot.active)return previous
      const result:Run={...run,status:'queued',position:slot.waiting,queuedBehind:slot.active,events:[
        ...run.events??[],{at:run.submittedAt!,kind:'queued',text:'等待同一项目的运行结束'},
      ],workers:run.workers.map(w=>({...w,state:'waiting',action:w.parent?'尚未派发':'排队中 · 第 '+slot.waiting+' 位'}))}
      projections.set(run,result)
      return result
    }
    const startedAt=Math.max(slot.at,run.submittedAt!)
    const stable=previous?.startedAt===startedAt &&
      (previous.status==='paused'||(previous.endedAt!=null && now>=previous.endedAt))
    const result=stable?previous:materialize(run,startedAt,Math.max(now,startedAt))
    if(result!==previous)projections.set(run,result)
    if(result.endedAt)slot.at=result.endedAt
    else slot.active=run.id
    slots.set(key,slot)
    return result
  })
  return views.reverse()
}

export function retrySnapshot(raw:Run,now:number,id:string):Run {
  const ids=new Map(raw.workers.map((w,i)=>[w.id,id+'-w'+(i+1)]))
  const workers=raw.workers.map((w):Worker=>({...w,id:ids.get(w.id)!,parent:w.parent&&ids.get(w.parent),
    stopped:undefined,error:undefined,delivery:1,state:w.parent?'waiting':'running',
    action:w.parent?'等待上级派发':'重新核对上轮未交付的任务'}))
  return {...raw,id,workers,status:'running',submittedAt:now,elapsed:0,retryOf:raw.id,
    requestId:'retry-'+id,events:[{at:now,kind:'retry',text:'沿用原任务和输入，重新派发'}],
    endedAt:undefined,pausedAt:undefined,pausedMs:undefined,deliveredAt:undefined,
    startedAt:undefined,checks:undefined,error:undefined,retriedBy:undefined,queuedBehind:undefined}
}

