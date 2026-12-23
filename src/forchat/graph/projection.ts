import type { Raw } from '../types'
import type { Worker } from '../../data/runs'
import type { GlyphName } from '../../shared/Glyph'
import { indexBranches } from '../../topology/branches'

export const string=(value:unknown)=>typeof value==='string'?value.trim():''
const number=(n:unknown)=>typeof n==='number'&&Number.isSafeInteger(n)&&n>0?n:undefined

const labels:Record<string,string>={
  queued:'排队中',pending:'等待中',waiting:'等待中',paused:'已暂停',external:'外部执行',running:'运行中',
  cancelled:'已取消',interrupted:'已中断',killed:'已终止',stopped:'已停止',failed:'失败',done:'已完成',
  unknown:'状态未知',finished:'执行结束',awaiting_acceptance:'等待接收',partial:'部分交付',rejected:'未通过',
}
export const statusName=(name:string)=>Object.hasOwn(labels,name)?labels[name]:name||'状态未知'

export interface Instance extends Worker {
  raw:Raw
  status:string
  summary:string
  template:string
}
export function problem(worker:Instance){
  return ['failed','killed','interrupted','rejected','cancelled','stopped','partial'].includes(worker.status)
}

function glyph(role:string,parent?:string):GlyphName{
  if(!parent)return 'control'
  const types:[RegExp,GlyphName][]=[
    [/review|verify|审查|复核|验收|评测/i,'review'],[/test|测试/i,'test'],
    [/manager|coordinator|lead|协调|主控/i,'orchestrator'],[/frontend|browser|页面|前端/i,'browser'],
    [/design|交互|设计/i,'design'],[/search|研究|检索/i,'search'],[/data|数据库/i,'database'],
    [/server|backend|服务|后端/i,'server'],[/writer|author|写作|文案/i,'write'],
  ]
  return types.find(([re])=>re.test(role))?.[1]??'chip'
}

function instance(raw:Raw):Instance {
  const id=string(raw.id)
  const status=string(raw.status)||'unknown'
  const template=string(raw.template)
  // Display names reset between deliveries. The server's Work path is stable.
  const work=string(raw.workId).split('/')
  const name=string(raw.name)||string(raw.assignmentName)||(raw.workKind==='inspection'?'独立验收':
    work.length>1&&!/^work-[a-f0-9]{16}$/.test(work.at(-1)!)&&work.at(-1))||template||id
  const parent=string(raw.parent)||undefined
  const summary=string(raw.summary)
  const task=string(raw.task)
  return {
    raw,id,parent,task,name,summary,status,template,definitionId:template,delivery:number(raw.delivery),
    action:string(raw.action)||string(raw.current_tool)||summary,
    state:status==='running'?'running':status==='done'?'done':'waiting',
    instruction:task,glyph:glyph(name+' '+template,parent),
  }
}

// A template can dispatch itself any number of times. Identity comes from the
// run and worker IDs, never the template, display name or delivery number.
export function projectGraph(runId:string,nodes:Raw[],workOnly=false) {
  const requirements=workOnly&&nodes.some(n=>string(n.workId))
  if(requirements)nodes=nodes.filter(n=>string(n.workId)&&!n.replacedBy)
  const instances=new Map<string,Instance>()
  for(const node of nodes){
    const worker=instance(node)
    if(!worker.id||instances.has(worker.id))return {error:'实例编号缺失或重复，请重新读取拓扑。'} as const
    instances.set(worker.id,worker)
  }
  const seen=new Set<string>()
  for(const worker of instances.values()){
    const active=new Set<string>()
    let current:Instance|undefined=worker
    while(current&&!seen.has(current.id)){
      if(active.has(current.id))return {error:'实例父子关系形成循环，请重新读取拓扑。'} as const
      active.add(current.id)
      current=current.parent?instances.get(current.parent):undefined
    }
    for(const id of active)seen.add(id)
  }
  // Don't connect a worker with a missing parent to a different root.
  const missing=new Set<string>()
  const workers=Array.from(instances.values(),w=>{
    if(!w.parent||instances.has(w.parent))return w
    missing.add(w.id)
    return {...w,parent:undefined}
  })
  const tree=indexBranches(workers)
  return {runId,tree,instances,workers,missing,requirements} as const
}

export type Projection=Extract<ReturnType<typeof projectGraph>,{runId:string}>

const events:Record<string,string>={
  run_started:'开始运行',run_finished:'执行结束',run_resumed:'恢复运行',
  board_published:'发布需求',task_claimed:'认领需求',worker_awakened:'唤醒 Worker',
  background_started:'启动后台命令',background_finished:'后台命令结束',
  worker_created:'创建实例',worker_started:'开始执行',worker_queued:'实例排队',worker_done:'执行结束',
  worker_followup_requested:'请求续派',worker_followup_started:'开始续派',worker_followup_cancelled:'取消续派',
  worker_resumed:'恢复实例',worker_restarted:'实例重启',worker_hard_killed:'强制终止',worker_killed_on_shutdown:'关闭时终止',
  worker_stop_requested:'请求停止',worker_error:'实例错误',worker_status_updated:'更新状态',
  worker_terminal_taken:'用户接管终端',worker_terminal_returned:'已交还终端',
  user_steering_queued:'追加指令已排队',user_steering:'已接收追加指令',worker_replaced:'实例已移交',
  report:'提交报告',report_pending:'报告待补',tool_call:'调用工具',checks_result:'检查结果',checks_invalidated:'检查已失效',
  worker_artifact_written:'写入运行附件',spawn_rejected:'拒绝派发',budget_exhausted:'额度用尽',
  report_rejected:'退回报告',worker_delivery_preserved:'保留交付',worker_usage:'用量',
  report_repair_requested:'请求返修',report_repair_blocked:'返修受阻',handoff_accepted:'接收交付',tool_rejected:'工具被拒绝',
}
export function eventName(item:Raw) {
  const type=string(item.type)
  return Object.hasOwn(events,type)?events[type]:type||'事件'
}
const wakes:Record<string,string>={job:'后台命令完成',message:'收到新消息',child:'子项已返回',commit:'中间提交',stop:'停止请求',timeout:'等待到期',board:'新任务就绪'}
export const wakeName=(reason:string)=>Object.hasOwn(wakes,reason)?wakes[reason]:reason
export function eventDescription(item:Raw,checks:Raw[]=[]) {
  if(item.type==='worker_awakened')return wakeName(string(item.reason))+(typeof item.elapsed==='number'?' · 等待 '+item.elapsed.toFixed(1)+' 秒':'')
  if(item.type==='task_claimed')return [string(item.workId),string(item.detail)].filter(Boolean).join(' · ')
  if(item.type==='background_finished')return string(item.jobId)+' · '+statusName(string(item.status))+(typeof item.exitCode==='number'?' · 退出码 '+item.exitCode:'')
  if(item.type==='worker_terminal_returned'&&typeof item.manualCommands==='number')
    return '手动执行 '+item.manualCommands+' 条命令'+(item.workspaceChanges?'，工作区操作 '+item.workspaceChanges+' 次':'')
  const verdict=string(item.verdict)||(item.passed===true?'通过':item.passed===false?'未通过':'')
  let detail=string(item.detail)||string(item.reason)
  if(checks.length&&['check_failed','check_unavailable'].includes(string(item.reason))) {
    // Keep any diagnostic beyond the rows, including the first line of a compiler error.
    const repeated=new Set(checks.flatMap(row=>{
      const prefix='- '+string(row.name)+': FAIL'
      if(string(row.error))return [prefix+'（'+string(row.error)+'）']
      return row.status==='fail'&&typeof row.exit_code==='number'?[prefix+'(exit='+row.exit_code+')']:[]
    }))
    detail=detail.split('\n').filter(line=>!repeated.has(line.trim())).join('\n')
  }
  return [verdict,detail,item.reported===false?'未提交报告':''].filter(Boolean).join(' · ')
}
export function timeLabel(value:unknown) {
  if(typeof value!=='number')return ''
  const date=new Date(value<1e11?value*1000:value)
  return Number.isFinite(date.valueOf())?date.toLocaleTimeString('zh-CN',{hour12:false}):''
}
