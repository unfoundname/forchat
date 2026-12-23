import { Boxes, ChevronUp, CircleStop, Copy, FileText, ListChecks, MessagesSquare, Replace, Workflow } from 'lucide-react'
import type { Worker } from '../data/runs'
import { buildForest } from '../requirements/model'
import { copyText, type ContextAction } from '../shared/context'
import { initialWorkers } from '../studio/seeds'
import type { Monitor } from './model'

export const definitionOf = (worker:Worker) =>
  worker.definitionId ?? initialWorkers.find(w => w.name === worker.name)?.id

export function showRequirement({store,run,browse}:Monitor, worker:Worker) {
  const owner = store.forRun(run)
  const repo = store.repositories.find(r => run.projectId ? r.id === run.projectId : r.project === run.project)
  if (!owner || !repo) return
  const forest = buildForest([owner],store.records,store.inbox,repo)
  const node = forest.forWorker(run.id,worker.id)
  browse({id:repo.id,section:'requirements',need:node?.id})
}

export function workerMenu(monitor:Monitor,worker:Worker,actions:ContextAction[] = []) {
  const {run,inspect,store}=monitor
  const definition=definitionOf(worker)
  const items:ContextAction[]=[...actions]
  if (monitor.worker?.id!==worker.id) items.push({label:'查看执行详情',icon:FileText,action:()=>inspect(worker.id)})
  if (worker.parent) items.push({label:'查看上级 Worker',icon:ChevronUp,action:()=>inspect(worker.parent)})
  if (!worker.auxiliary) items.push({label:'在项目中查看需求',icon:ListChecks,action:()=>showRequirement(monitor,worker)})
  items.push({label:'打开会话',icon:MessagesSquare,action:()=>monitor.discuss(run)})
  if (definition) items.push({label:'查看 Worker 定义',icon:Boxes,action:()=>monitor.openWorkflow(run.workflowId,'workers',definition)})
  items.push({label:'查看当前编排',icon:Workflow,action:()=>monitor.openTool('workflows',run.workflowId)},
    {label:'复制下发需求',icon:Copy,action:()=>copyText(worker.instruction),separator:true})
  const history=monitor.focusedIssue
  const prior=history?.worker?.id===worker.id && history.delivery<(worker.delivery??1)
  if (!prior && run.submittedAt!=null && ['running','paused'].includes(run.status) && worker.parent && worker.state!=='done') {
    items.push({label:'替换 Worker',icon:Replace,action:()=>store.control(run,'replace-worker',worker.id),separator:true})
    if (!worker.stopped) items.push({label:'停止 Worker',icon:CircleStop,action:()=>store.control(run,'stop-worker',worker.id)})
  }
  return items
}
