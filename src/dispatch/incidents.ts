import type { Run, RunEvent, Worker } from '../data/runs'

export type Incident = {
  id:string
  run:Run
  worker?:Worker
  title:string
  detail:string
  path:string[]
  state:'open'|'recovering'|'resolved'|'stopped'
  kind:'worker'|'check'|'run'
  at?:number
  successor?:Run
  affected:number
  delivery:number
  keywords:string
}

const projectOf = (run:Run) => run.projectId ?? run.project
const runKey = (run:Run,id:string) => JSON.stringify([projectOf(run),id])
const priority = {open:0,recovering:1,stopped:2,resolved:3}

// A feedback request and a new run based on an earlier version are not retries.
function retryIndex(runs:Run[]) {
  const records = new Map(runs.map(run=>[runKey(run,run.id),run]))
  const next = new Map<Run,Run>()
  for (const run of runs) {
    const parent = run.retryOf && records.get(runKey(run,run.retryOf))
    if (!parent || parent.sessionId && run.sessionId && parent.sessionId!==run.sessionId)continue
    if (parent.retriedBy===run.id || (next.get(parent)?.submittedAt??-1)<(run.submittedAt??0)) next.set(parent,run)
  }
  for (const run of runs) {
    const child = run.retriedBy && records.get(runKey(run,run.retriedBy))
    if (!child || child.retryOf && child.retryOf!==run.id)continue
    if (!child.sessionId || !run.sessionId || child.sessionId===run.sessionId) next.set(run,child)
  }
  const latest = new Map<Run,Run>()
  return (run:Run) => {
    let tail=run
    const seen=new Set<Run>()
    while (next.has(tail) && !latest.has(tail)) {
      if (seen.has(tail))return
      seen.add(tail)
      tail=next.get(tail)!
    }
    tail=latest.get(tail)??tail
    for(const item of seen)latest.set(item,tail)
    return tail===run?undefined:tail
  }
}

function retryState(run:Run):Incident['state'] {
  if(run.status==='stopped')return 'stopped'
  if(run.status==='failed')return 'open'
  if(['review','done','feedback'].includes(run.status))return 'resolved'
  return 'recovering'
}

function inspect(run:Run,successor:Run|undefined):Incident[] {
  const events=run.events??[]
  const failure=events.find(e=>e.kind==='failure')
  const failed=run.checks?.filter(c=>c.status==='fail')??[]
  if(!failed.length&&!failure&&!run.error&&run.status!=='failed'&&run.status!=='stopped'
    && !run.workers.some(w=>w.stopped||w.error) && !events.some(e=>e.kind==='stop-worker'||e.previousError))return []

  const workers=new Map(run.workers.map(w=>[w.id,w]))
  const children=new Map<string,Worker[]>()
  for(const w of run.workers) {
    if(!w.parent)continue
    if(!children.has(w.parent))children.set(w.parent,[])
    children.get(w.parent)!.push(w)
  }
  const issues=new Map<string,Incident>()
  let hasCause=false
  const leafTime=failure?.at??run.endedAt??run.deliveredAt
  function add(kind:Incident['kind'],worker:Worker|undefined,detail:string,state:Incident['state'],
    at=leafTime,delivery=worker?.delivery??1,tag='') {
    const id=JSON.stringify([projectOf(run),run.id,worker?.id??null,delivery,tag])
    if(issues.has(id))return
    if(state==='open')hasCause=true
    const path:string[]=[]
    const names:string[]=[]
    const seen=new Set<string>()
    for(let w=worker;w&&!seen.has(w.id);w=w.parent?workers.get(w.parent):undefined) {
      seen.add(w.id)
      path.push(w.task)
      names.push(w.name)
    }
    path.reverse()
    const queue=worker?[worker]:[]
    const descendants=new Set(queue.map(w=>w.id))
    for(const parent of queue)for(const child of children.get(parent.id)??[]) {
      if(descendants.has(child.id))continue
      descendants.add(child.id)
      queue.push(child)
    }
    const title=worker?.task??run.title
    const target=state==='resolved'?undefined:successor
    const keywords=[run.project,run.projectId,run.sessionId,run.id,run.title,run.workflow,run.workflowVersion,
      run.branch,worker?.id,worker?.requirementId,...names,...path,detail,target?.id,target?.title,
      ...failed.filter(c=>c.workerId===worker?.id).map(c=>c.label)].filter(Boolean).join(' ').toLowerCase()
    issues.set(id,{id,kind,run,worker,title,detail,path,keywords:keywords+' 第 '+delivery+' 轮交付',at,delivery,successor:target,
      state:target?retryState(target):state,affected:worker?descendants.size-1:run.workers.filter(w=>w.state!=='done').length})
  }

  // Stopping a whole run marks all unfinished workers as stopped. Only the
  // run was stopped explicitly; those derived child flags are not incidents.
  if(run.status==='stopped') {
    const stop=events.find(e=>e.kind==='stop')
    add('run',undefined,stop?.text??'本轮已停止','stopped',stop?.at??run.endedAt)
    return [...issues.values()]
  }

  const pauses=new Map<string,RunEvent>()
  for(const event of events) {
    if(!event.workerId)continue
    const worker=workers.get(event.workerId)
    if(!worker)continue
    if(event.kind==='stop-worker')pauses.set(worker.id,event)
    if(event.kind!=='replace-worker')continue
    const stop=pauses.get(worker.id)
    if(!stop&&!event.previousError)continue
    pauses.delete(worker.id)
    const round=stop?.delivery??Math.max(1,(event.delivery??2)-1)
    const finished=worker.state==='done' && !worker.error && !worker.stopped
    const replacedAgain=(worker.delivery??1)>(event.delivery??round+1)
    const stoppedAgain=worker.stopped||worker.error
    const outcome=finished?'替换后已交付':replacedAgain?'已再次替换':stoppedAgain?'替换后再次中断':'已替换，等待本轮交付'
    const cause=event.previousError??stop?.text
    add('worker',worker,outcome+' · '+cause,finished||replacedAgain?'resolved':stoppedAgain?'stopped':'recovering',stop?.at??event.at,round)
  }

  for(const w of run.workers) {
    const stop=pauses.get(w.id)
    if(!w.stopped&&!w.error&&!stop)continue
    if(!w.parent&&w.error===run.error&&run.workers.some(c=>c.parent&&(c.stopped||c.error)))continue
    if(!w.parent&&w.error===run.error&&failed.length)continue
    add('worker',w,w.error||stop?.text||'实例已停止，缺少交付记录','open',stop?.at,stop?.delivery)
  }
  // Prefer specific checks over a second representation in the controller's
  // totals. A failure lacking any usable worker still stays visible.
  const specific=failed.filter(c=>c.workerId&&workers.has(c.workerId)&&c.label!=='主控汇总')
  for(const check of specific)add('check',workers.get(check.workerId!),check.detail||check.label,'open')
  for(const check of failed) {
    if(specific.includes(check))continue
    if(hasCause&&['子项交付','独立验收','主控汇总'].includes(check.label))continue
    const worker=check.workerId?workers.get(check.workerId):undefined
    add('check',worker,check.detail||check.label,'open',leafTime,worker?.delivery,worker?'':check.label)
  }
  if((run.status==='failed'||run.error||failure)&&!failed.length&&!hasCause)
    add('run',undefined,run.error||failure?.text||'运行失败，尚无详细信息','open')
  return [...issues.values()]
}

export function incidents(runs:Run[]):Incident[] {
  const latest=retryIndex(runs)
  return runs.flatMap(run=>inspect(run,latest(run))).sort((a,b)=>
    priority[a.state]-priority[b.state] || (b.at??0)-(a.at??0) || b.run.workers.length-a.run.workers.length || a.id.localeCompare(b.id))
}
