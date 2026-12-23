import { request, segment } from '../api'
import { readGraph } from './useRunGraph'
import type { Raw } from '../types'

export type CommandRun={id:string;status:string;canRetry?:boolean;retryOf?:string;raw?:Raw}
export type CommandWorker={id:string;parent?:string|null;status:string;delivery?:number;name:string;task:string}
export type Target={
  run:CommandRun;projectId:string;executor:string;finished:boolean;worker?:CommandWorker;guarded?:boolean;requestId?:string
}
export type Action='pause'|'resume'|'stop'|'message'|'direct'|'stopWorker'|'replace'|'retry'
export type Result={
  note:string;replacement?:{old:string;next:string};retryId?:string
}

const activeWorkers=['pending','queued','running']
const recoverableWorkers=[...activeWorkers,'killed','interrupted','failed']

function checkpoint(run:CommandRun){
  const kind=run.raw?.outcome
  const key=kind==='network_interrupted'?'networkCheckpoint':kind==='balance_required'?'balanceCheckpoint':undefined
  if(!key||typeof run.raw?.[key]!=='number'||run.raw[key]<=0)return
  return {key,stamp:run.raw[key],kind}
}

export function available({run,executor,finished,worker,guarded}:Target,action:Action) {
  if(action==='resume'&&finished&&executor==='finished')return run.status==='failed'&&run.raw?.canResume===true&&
    !!checkpoint(run)
  if(action==='resume'&&!finished&&executor==='interrupted')return run.raw?.canResume===true
  if(action==='retry')return (run.canRetry??run.raw?.canRetry)===true&&
    ['finished','cancelled','interrupted'].includes(executor)
  if(finished||!['running','paused','queued'].includes(executor))return false
  if(action==='pause')return executor!=='paused'
  if(action==='resume')return executor==='paused'
  if(action==='stop')return true
  if(executor==='queued')return false
  if(action==='message')return true
  if(action==='direct')return !!guarded&&!!worker?.parent&&!!worker.delivery&&activeWorkers.includes(worker.status)
  return !!worker?.parent&&(action==='replace'?recoverableWorkers:activeWorkers).includes(worker.status)
}

// The server's resume endpoint also allows a new stage on some finished
// runs. A paused-run control must never deliberately start that operation.
// Worker URLs identify an instance, not a delivery, so recheck both.
async function recheck(target:Target,action:Action,signal?:AbortSignal) {
  const graph=await readGraph(target.run.id,undefined,signal)
  const saved=checkpoint(target.run)
  if(action==='resume'&&target.finished&&graph.finished&&graph.executor_status===target.executor
       &&saved&&graph[saved.key]===saved.stamp)return
  if(graph.finished||graph.executor_status!==target.executor)throw Error('运行状态已经变化，请按最新状态操作。')
  if(action!=='replace'&&action!=='stopWorker'&&action!=='direct')return
  const worker=target.worker!
  const node=Array.isArray(graph.nodes)&&graph.nodes.find(item=>item?.id===worker.id)
  if(!node||node.parent!==worker.parent||node.status!==worker.status||node.delivery!==worker.delivery)
    throw Error('实例或交付轮次已变化，请重新选择。')
}

export function command(target:Target,action:Action,input:string) {
  if(!available(target,action))throw Error('当前状态不支持这项操作。')
  const run=segment(target.run.id)
  const path='/runs/'+run
  if(action==='resume'&&target.finished){
    const saved=checkpoint(target.run)
    if(!saved)throw Error('恢复点已变化，请核对运行记录。')
    return {path:path+'/resume',payload:{expectedState:saved.kind,[saved.key]:saved.stamp}}
  }
  if(action==='resume'&&target.executor==='interrupted')return {path:path+'/resume',payload:{expectedState:'interrupted'}}
  if(action==='resume'&&target.guarded)return {path:path+'/resume',payload:{expectedState:'paused'}}
  if(action==='retry') {
    if(!/^[a-z0-9][a-z0-9-]{7,47}$/.test(input))throw Error('请重新发起重试。')
    return {path:'/projects/'+segment(target.projectId)+path+'/retry',payload:{requestId:input}}
  }
  if(action==='message'||action==='direct') {
    if(!input.trim())throw Error('请输入给主控的补充指令。')
    return {path:path+'/message',payload:{text:input.trim(),
      ...(target.guarded?{requestId:target.requestId??crypto.randomUUID()}:{}),
      ...(action==='direct'?{worker_id:target.worker!.id,delivery:target.worker!.delivery}:{})}}
  }
  if(action==='stopWorker'||action==='replace') {
    const worker=segment(target.worker!.id)
    // Omit task for replacement. Graph.task is a clipped preview, and
    // sending it back would overwrite the original unabridged requirement.
    return {path:path+'/workers/'+worker+(action==='replace'?'/replace':'/stop'),...(target.guarded?{payload:{delivery:target.worker!.delivery}}:{})}
  }
  return {path:path+'/'+action}
}

export function receipt(target:Target,action:Action,status:number,data:Raw):Result {
  const id=target.run.id
  if(!data||typeof data!=='object')throw Error('没有取得操作回执，请在运行记录中核对。')
  if(action==='retry') {
    if(status===202&&typeof data.id==='string'&&data.id!==id&&data.id&&data.retry_of===id)
      return {retryId:data.id,note:'已提交原任务重试'}
  }else if(action==='direct'){
    if(status===202&&data.run_id===id&&data.worker_id===target.worker?.id&&data.queued===true)
      return {note:'指令已排入所选实例，等待接收。'}
  }else if(action==='message') {
    if(status===202&&data.run_id===id&&data.queued===true)
      return {note:'指令已排入主控队列，尚未确认处理。'}
  }else if(action==='replace') {
    if(status===200&&data.old===target.worker?.id&&typeof data.old==='string'&&
      typeof data.new==='string'&&data.new&&data.new!==data.old)
      return {replacement:{old:data.old,next:data.new},note:'已创建替换实例 '+data.new+'，等待拓扑更新。'}
  }else if(status===200&&data.id===id) {
    if(action==='stopWorker'&&data.worker_id===target.worker?.id&&data.stopped===true)
      return {note:'已提交实例停止请求。'}
    if(action==='stop'&&typeof data.stopped_workers==='number')
      return {note:data.stopped_workers?'已提交停止请求。':'没有可停止的执行实例。'}
    if((action==='pause'||action==='resume')&&data[action]===true)
      return {note:action==='pause'?'已提交暂停请求。':'已提交恢复请求。'}
  }
  throw Error('操作回执与请求不符，请在运行记录中核对。')
}

export async function submitCommand(target:Target,action:Action,input:string,signal?:AbortSignal) {
  const {path,payload}=command(target,action,input)
  if(action!=='retry')await recheck(target,action,signal)
  signal?.throwIfAborted()
  const response=await request(path,{
    method:'POST',signal,
    ...(payload?{headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}:{}),
  })
  return receipt(target,action,response.status,await response.json())
}
