import type {HostProject,HostRun,HostSession,Inventory} from '../types'
import {statusName} from '../graph/projection'

export const categories={active:'执行中',issues:'异常',review:'待验收',finished:'已结束',all:'全部'}
export type Category=keyof typeof categories

const ongoing=new Set(['running','paused','queued','pending','external','waiting','starting'])
const exceptions=new Set(['failed','interrupted','rejected','partial','invalidated','killed','error','blocked','timed_out'])
const ended=new Set(['done','finished','stopped','cancelled','completed'])
const label:Record<string,string>={invalidated:'已失效',error:'执行错误',blocked:'受阻',timed_out:'已超时',completed:'已完成',starting:'启动中'}

export interface DispatchRow {
  key:string
  project:HostProject
  run:HostRun
  workflow:string
  activity:string
  status:string
  group:Exclude<Category,'all'>|'other'
  source?:HostSession
  archive?:HostSession
  terms:string
}

export function rowKey(projectId:string,runId:string){return JSON.stringify([projectId,runId])}

export function dispatchRows(data:Inventory) {
  const workflows=new Map(data.workflows.map(w=>[w.id,w.name]))
  const rows:DispatchRow[]=[]
  for(const project of data.projects) {
    if(project.archived)continue
    const sessions=new Map(project.sessions.filter(s=>!s.archived&&!s.archiveOnly).map(s=>[s.id,s]))
    for(const run of project.runs) {
      const key=rowKey(project.id,run.id)
      const archive=run.sessionId?sessions.get(run.sessionId):undefined
      // A maintenance journal may point to a separate source conversation.
      // If that conversation is missing, do not silently open an unrelated one.
      const source=run.sourceSessionId?sessions.get(run.sourceSessionId):archive
      const review=(run.raw.humanReview as {status?:string}|undefined)?.status
      const status=review==='approved'?'用户已验收':review==='pending'?'待验收':review==='changes_requested'?'已反馈':
        Object.hasOwn(label,run.status)?label[run.status]:statusName(run.status)
      const group=ongoing.has(run.status)?'active':exceptions.has(run.status)?'issues':
        review==='pending'?'review':ended.has(run.status)?'finished':'other'
      const workflow=run.workflowId?workflows.get(run.workflowId)??run.workflowId:''
      const activity=typeof run.raw.failureReason==='string'&&run.raw.failureReason||run.task
      const terms=[project.name,project.id,run.title,run.id,run.task,activity,workflow,run.workflowId,
        source?.title,archive?.title,run.sessionId,run.sourceSessionId,run.sourceMessageId,run.status,status].join(' ').toLowerCase()
      rows.push({key,project,run,workflow,status,group,source,archive,activity,terms})
    }
  }
  return rows.sort((a,b)=>Number(b.group==='active')-Number(a.group==='active')||b.run.order-a.run.order)
}

export function filterRows(rows:DispatchRow[],scope:string,query:string,category:Category) {
  const counts={active:0,issues:0,review:0,finished:0,all:0}
  const terms=query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const items=rows.filter(row=>{
    if(scope&&row.project.id!==scope||!terms.every(t=>row.terms.includes(t)))return false
    counts.all++
    if(row.group!=='other')counts[row.group]++
    return category==='all'||category===row.group
  })
  return {items,counts}
}
