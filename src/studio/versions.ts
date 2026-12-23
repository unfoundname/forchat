import type { Definition, Workflow } from './types'
import { initialFlows, initialWorkers } from './seeds'
import { seedVersions } from './versionSeeds'

/** The active catalog refers to shared workers. Only history owns frozen copies. */
export interface WorkflowSnapshot {
  version:string
  /** Local ancestry is separate from the backend's new draft id, baseId and server diff. */
  workflowId?:string
  revisionId?:string
  previousVersion?:string
  previousRevisionId?:string
  server?:{id:string;baseId:string;diff:string}
  at:string
  note:string
  flow:Workflow
  workers:Definition[]
  delegateNames?:Record<string,string>
  /** Identifies an existing example dataset. Local revisions never inherit it. */
  sample?:number
}

export type Versions = Record<string, WorkflowSnapshot[]>
export interface CatalogData {
  flows:Workflow[]
  workers:Definition[]
  versions?:Versions
}

const builtins: Versions = Object.fromEntries(initialFlows.map(flow =>
  [flow.id, seedVersions(flow, initialWorkers)]
))

function nextVersion(previous?:WorkflowSnapshot) {
  if (!previous) return '1.0.0'
  const [major,minor,patch] = previous.version.split('.')
  return [major,minor,Number(patch)+1].join('.')
}

function describe(previous:WorkflowSnapshot|undefined, flow:Workflow, workers:Definition[]) {
  if (!previous) return '创建工作流'
  const before = previous.flow
  const added = workers.filter(w => !before.members.includes(w.id))
  const removed = previous.workers.filter(w => !flow.members.includes(w.id))
  if (added.length) return '引用 ' + added.map(w=>w.name).join('、')
  if (removed.length) return '移除 ' + removed.map(w=>w.name).join('、')
  if (JSON.stringify(before.hooks)!==JSON.stringify(flow.hooks)) return '调整工作流 Hooks'
  if (before.maxDepth!==flow.maxDepth || before.maxWorkers!==flow.maxWorkers) return '调整工作流派发上限'
  if (before.name!==flow.name) return '重命名为 ' + flow.name
  if (before.description!==flow.description) return '修改工作流用途'
  return '调整派发关系'
}

export function appendVersion(versions:Versions, flow:Workflow, library:Definition[], at:string, note?:string) {
  const list = versions[flow.id] ?? []
  const previous = list.at(-1)
  const workers = flow.members.flatMap(id => library.filter(w => w.id === id))
  if (previous && JSON.stringify(previous.flow)===JSON.stringify(flow) &&
      JSON.stringify(previous.workers)===JSON.stringify(workers)) return versions
  const targets = new Set(workers.flatMap(w=>w.delegates))
  const delegateNames = Object.fromEntries(library.filter(w=>targets.has(w.id)).map(w=>[w.id,w.name]))
  const snapshot:WorkflowSnapshot = {
    version:nextVersion(previous), at, note:note ?? describe(previous,flow,workers),
    workflowId:flow.id, revisionId:crypto.randomUUID(),
    previousVersion:previous?.version, previousRevisionId:previous?.revisionId,
    ...structuredClone({flow, workers}), delegateNames,
  }
  return { ...versions, [flow.id]:[...list,snapshot] }
}

/** Upgrade pre-history local catalogs without relabeling edits as sampled versions. */
export function withVersions(data:CatalogData, at:string):CatalogData & {versions:Versions} {
  let versions=data.versions ?? {}
  for (const flow of data.flows) {
    const stored=versions[flow.id]
    if (!stored?.length) {
      versions={...versions,[flow.id]:builtins[flow.id]??[]}
      versions=appendVersion(versions,flow,data.workers,at,'保留本地编排')
    } else if (stored.some(s=>!s.revisionId || !s.workflowId)) {
      // Use the stored chronology, never the pair selected by the comparison UI.
      const upgraded:WorkflowSnapshot[]=[]
      for (const snapshot of stored) {
        const parent=upgraded.at(-1)
        upgraded.push({
          ...snapshot,workflowId:flow.id,revisionId:snapshot.revisionId??crypto.randomUUID(),
          previousVersion:parent?.version,previousRevisionId:parent?.revisionId,
        })
      }
      versions={...versions,[flow.id]:upgraded}
    }
  }
  return { ...data, versions }
}

export function changeFlow(data:CatalogData, flow:Workflow, at:string, note?:string) {
  const {flows,workers,versions} = withVersions(data,at)
  return {
    ...data,
    flows:flows.some(f=>f.id===flow.id) ? flows.map(f=>f.id===flow.id ? flow : f) : [...flows,flow],
    versions:appendVersion(versions,flow,workers,at,note),
  }
}

export function changeWorker(data:CatalogData, worker:Definition, at:string) {
  const current = withVersions(data,at)
  const workers = current.workers.some(w=>w.id===worker.id)
    ? current.workers.map(w=>w.id===worker.id ? worker : w) : [...current.workers,worker]
  let versions = current.versions
  const flows = current.flows.map(flow=>{
    if (!flow.members.includes(worker.id)) return flow
    const edges = flow.edges.filter(([from,to])=>from!==worker.id || worker.delegates.includes(to))
    const updated = edges.length===flow.edges.length ? flow : {...flow, edges}
    versions = appendVersion(versions,updated,workers,at,'更新共享定义 '+worker.name)
    return updated
  })
  return { ...data, flows, workers, versions }
}

