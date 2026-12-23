import type { Repository } from '../data/repositories'
import type { Run, RunStatus } from '../data/runs'
import type { Conversation } from '../session/model'
import { isLocalRepository } from './local'

// Legacy sample runs predate project IDs. They must never match local folders.
export function inProject(run:Run,repo:Repository) {
  return run.projectId ? run.projectId===repo.id :
    !isLocalRepository(repo) && !run.sessionId && run.project===repo.project
}

const captions:Record<RunStatus,string> = {
  running:'运行中',queued:'排队中',paused:'已暂停',review:'待验收',
  done:'已完成',feedback:'已反馈',failed:'失败',stopped:'已停止',
}
export function runStage(run:Run, accepted:string[]) {
  if (accepted.includes(run.id)) return '已通过'
  if (run.status==='feedback'||run.supersededBy) return '已反馈'
  if (run.status==='running' && run.phase==='checking') return '机器验收中'
  return captions[run.status]
}

export function isProcessing(run:Run) {
  return run.status==='running'||run.status==='queued'||run.status==='paused'
}

export function hasResult(run:Run) {
  return run.status==='done'||run.status==='feedback'||run.status==='review'
}

export function machineStage(run:Run) {
  if (run.status==='failed' && run.checks?.some(c=>c.status==='fail')) return '机器检查未通过'
  if (run.events?.some(e=>e.kind==='pass') ||
    (run.checks?.length && run.checks.every(c=>c.status==='pass'))) return '机器检查通过'
  return ''
}

type Link = { id:string; kind:'retry'|'revision'|'base' }
type OwnedRun = {run:Run; session:Conversation; order:number}
export interface Version extends OwnedRun {version:number;root:string}

// A retry inherits the old run's fields. It is not another revision of the
// old run's precursor. The selected development baseline is tracked separately.
function origins(run:Run, scope:Map<string,OwnedRun>):Link[] {
  const links:Link[] = []
  const add=(id:string|undefined,kind:Link['kind'])=>{
    if (id && id!==run.id && scope.has(id) && !links.some(entry=>entry.id===id)) links.push({id,kind})
  }
  if (run.retryOf) add(run.retryOf,'retry')
  else add(run.revisionOf,'revision')
  add(run.baseRunId,'base')
  return links
}

export function projectVersions(records:Run[],sessions:Conversation[],repo:Repository) {
  const scoped = new Map(records.filter(r=>inProject(r,repo)).map(r=>[r.id,r]))
  const owned = new Map<string,OwnedRun>()
  for (const session of sessions) {
    if (session.projectId!==repo.id) continue
    let order=0
    for (const id of session.runIds) {
      const run=scoped.get(id)
      if(run && (!run.sessionId || run.sessionId===session.id)) owned.set(id,{run,session,order:++order})
    }
  }

  const versions = new Map<string,Version>()
  const parents = new Map<string,Link[]>()
  const children = new Map<string,Run[]>()
  const counters = new Map<string,number>()
  const ordered = [...owned.values()].sort((a,b)=>
    (a.run.submittedAt??0)-(b.run.submittedAt??0) || a.order-b.order || a.run.id.localeCompare(b.run.id))
  for (const {run} of ordered) parents.set(run.id,origins(run,owned))

  // Follow ancestors before numbering descendants, regardless of the order in
  // which sessions were opened. Sibling branches share the same counter.
  for (const entry of ordered) {
    const pending:OwnedRun[]=[]
    const visiting=new Set<string>()
    let current:OwnedRun|undefined=entry
    while (current && !versions.has(current.run.id)) {
      const id:string=current.run.id
      if (visiting.has(id)) break
      visiting.add(id)
      pending.push(current)
      const source=parents.get(id)?.[0]
      current=source && owned.get(source.id)
    }
    for (const item of pending.reverse()) {
      const source=parents.get(item.run.id)?.[0]
      const root=(source && versions.get(source.id)?.root) || item.run.id
      const version=(counters.get(root)??0)+1
      counters.set(root,version)
      versions.set(item.run.id,{...item,version,root})
    }
    for (const parent of parents.get(entry.run.id)!) {
      if (!children.has(parent.id)) children.set(parent.id,[])
      children.get(parent.id)!.push(entry.run)
    }
  }
  return {versions,parents,children,rows:records.flatMap(r=>versions.get(r.id)??[])}
}


