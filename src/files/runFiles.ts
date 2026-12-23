import type { Run, RunEvent, Worker } from '../data/runs'
import { sampleOf } from '../data/sessionSamples'
import type { FileItem } from './files'
import { textFile, visibleName } from './files'

export const eventTitles:Record<RunEvent['kind'],string> = {
  start:'开始执行', pause:'暂停', resume:'继续执行', stop:'停止运行', message:'收到补充要求',
  'stop-worker':'停止实例', 'replace-worker':'替换实例', retry:'返修', check:'机器检查',
  failure:'执行失败', pass:'检查通过', queued:'进入队列',
}
export const verdicts = {pass:'通过', fail:'未通过', pending:'待检查'}

export function workerHistory(run:Run,worker:Worker) {
  // A run-level event belongs to the coordinator, not to every leaf.
  const owns = (row:{workerId?:string})=>row.workerId ? row.workerId===worker.id : !worker.parent
  const events=(run.events??[]).filter(owns).sort((a,b)=>a.at-b.at)
  const checks=(run.checks??[]).filter(owns)
  const rounds=events.reduce((n,e)=>Math.max(n,e.delivery??0),worker.delivery??0)
  const error=worker.error || (!worker.parent ? run.error : undefined)
  return {events,checks,rounds,error}
}

function reportText(worker:Worker,run:Run) {
  const {events,checks,rounds,error}=workerHistory(run,worker)
  return [
    '# '+worker.task,
    ...(run.submittedAt!=null?['本地预演的执行记录，仅说明任务处理过程。']:[]),
    worker.instruction,
    '## 执行记录',worker.action,
    ...(rounds ? ['第 '+rounds+' 轮交付'] : []),
    ...(error ? ['## 执行异常',error] : []),
    ...(worker.checks?.length?['## 验收条件',worker.checks.map(c=>'- '+c).join('\n')]:[]),
    ...(checks.length?['## 机器验收', checks.map(c=>'- '+c.label+'（'+verdicts[c.status]+'） '+c.detail).join('\n')]:[]),
    ...(events.length?['## 活动记录', events.map(e=>[
      '- '+new Date(e.at).toLocaleString('zh-CN',{hour12:false}),
      e.delivery?'第 '+e.delivery+' 轮':'',eventTitles[e.kind],e.text,
    ].filter(Boolean).join('  ')).join('\n')]:[]),
    '## 来源',[run.project,run.workflow,worker.name].join(' / '),
  ].join('\n\n')
}

// Search and preview must agree on both the id and the displayed name. Listing
// names should never generate report bodies or read attachment bytes.
type Output={id:string;name:string;category:string;owner?:string}
const names=new WeakMap<Run,Output[]>()
function briefOf(run:Run,worker:Worker) {
  return {id:run.id+'-brief-'+worker.id,name:'需求简报.md'}
}
function reportOf(run:Run,worker:Worker) {
  if(worker.state!=='done'||worker.stopped||worker.error)return
  return {id:run.id+'-report-'+worker.id,name:visibleName(worker.task.replace(/[\\/:*?"<>|]/g,'').slice(0,68)+'.md')}
}
function deliveryOf(run:Run) {
  if(!['review','done','feedback'].includes(run.status))return
  const sample=sampleOf(run)
  if(!sample?.paragraphs.length)return
  return {id:run.id+'-delivery',name:visibleName(sample.artifactTitle.replace(/[\\/:*?"<>|]/g,'').slice(0,68)+'.md')}
}
export function outputNames(run:Run) {
  const cached=names.get(run)
  if(cached)return cached
  const root=run.workers.find(w=>!w.parent)
  if(!root)return []
  const rows:Output[]=[{...briefOf(run,root),category:'Agent 简报',owner:root.name}]
  for(const worker of run.workers) {
    const report=reportOf(run,worker)
    if(report)rows.push({...report,category:'Worker 产物',owner:worker.name})
  }
  const delivery=deliveryOf(run)
  if(delivery)rows.push({...delivery,category:'最终交付'})
  names.set(run,rows)
  return rows
}

// A selection in the comparison table and the delivered Markdown file share
// these exact UTF-16 offsets, even for identical headings and repeated lines.
export function deliveryDocument(run:Run) {
  const sample=sampleOf(run)
  let text='# '+sample.artifactTitle
  const offsets:number[]=[]
  for(const section of sample.paragraphs) {
    text+='\n\n## '+section.title+'\n\n'
    offsets.push(text.length)
    text+=section.text
  }
  return {text,offsets}
}

/** Project, conversation and worker views all use the same input and output references. */
export function runFiles(run:Run, attachments:FileItem[]=[], workerId?:string):FileItem[] {
  const assigned=workerId?run.workers.find(w=>w.id===workerId):run.workers.find(w=>!w.parent)
  if(!assigned)return []
  const inputs=attachments.filter(f=>!f.localOnly && f.origin==='user')
  const provided=assigned.inputIds
  // Early runs had no input manifest. An explicit [] is a positive record of zero inputs.
  const received=provided===undefined?inputs:inputs.filter(f=>provided.includes(f.id))
  const rows=workerId?[...received]:[...inputs]
  const brief=['# '+assigned.task, assigned.instruction, '## 工作流',run.workflow+(run.workflowVersion?' v'+run.workflowVersion:''),
    ...(received.length?['## 用户附件',received.map(f=>'- '+f.name).join('\n')]:[])].join('\n\n')
  const info=briefOf(run,assigned)
  rows.push(textFile(info.name,brief,{
    id:info.id,runId:run.id,workerId:assigned.id,origin:'agent',resource:'brief',
  }))
  for(const worker of workerId?[assigned]:run.workers) {
    const report=reportOf(run,worker)
    if(!report)continue
    rows.push(textFile(report.name,reportText(worker,run),{origin:'worker',id:report.id,
      workerId:worker.id,runId:run.id,resource:'artifacts',delivery:worker.delivery??1,path:worker.id+'/'+report.name}))
  }
  const delivery=!assigned.parent&&deliveryOf(run)
  if(delivery) {
    const {text}=deliveryDocument(run)
    rows.push(textFile(delivery.name,text,{id:delivery.id,runId:run.id,
      resource:'delivery-files',origin:'agent',path:'交付/'+delivery.name}))
  }
  return rows
}

