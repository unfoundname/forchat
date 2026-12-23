import {useMemo,useState} from 'react'
import type { Commit, Patch, Repository } from '../data/repositories'
import {runs, type Worker} from '../data/runs'
import {usePreference} from '../shared/preferences'
import {projectState, type ProjectView} from './changes'

type LocalCommit = Pick<Commit,'hash'|'title'|'time'> & { branch:string; paths:string[] }

export type GroupMode = 'folders' | 'tasks' | 'list'
type TaskOrigin = Pick<Patch,'runId'|'workerId'>
export type Group = { id:string; title:string; origin?:TaskOrigin; children:Map<string,Group>; entries:Patch[]; count:number }
const group = (id:string,title:string):Group => ({id,title,children:new Map(),entries:[],count:0})

// Worker identifiers are local to a run. Avoid delimiter collisions in group and index keys.
export const workerKey = (runId:string,workerId:string) => JSON.stringify([runId,workerId])

// Index the path through the work breakdown, including the coordinator's task.
const sources = new Map(runs.flatMap(run => {
  const byId = new Map(run.workers.map(w => [w.id,w]))
  return run.workers.map(worker => {
    const parents: Worker[] = []
    let cursor = worker.parent
    while (cursor && byId.has(cursor)) {
      const ancestor = byId.get(cursor)!
      parents.push(ancestor)
      cursor = ancestor.parent
    }
    const terms = [run.id,worker.id,worker.task,worker.name,worker.instruction,run.title,...parents.map(p => p.task)].join(' ')
    return [workerKey(run.id,worker.id), {parents:parents.reverse(),terms,worker}] as const
  })
}))

function organize(files:Patch[], mode:GroupMode) {
  const root = group('','')
  const groups = new Map<string,Group>()
  function descend(parent:Group, id:string, title:string, origin?:TaskOrigin) {
    let child = parent.children.get(id)
    if (!child) {
      child = group(id,title)
      child.origin = origin
      parent.children.set(id,child)
      groups.set(id,child)
    }
    child.count++
    return child
  }
  const parentIds = new Set(files.flatMap(f =>
    sources.get(workerKey(f.runId,f.workerId))?.parents.map(p => workerKey(f.runId,p.id)) ?? []))
  for (const patch of files) {
    let current = root
    if (mode === 'folders') {
      for (const name of patch.path.split('/').slice(0,-1)) {
        current = descend(current,current.id + '/' + name,name)
      }
    } else if (mode === 'tasks') {
      // The file row names the leaf task. Keep a coordinator's own file inside
      // its group together with files dispatched to descendants.
      const key = workerKey(patch.runId,patch.workerId)
      const source = sources.get(key)
      if (source) {
        const owners = parentIds.has(key) ? [...source.parents, source.worker] : source.parents
        for (const owner of owners) {
          const origin = {runId:patch.runId,workerId:owner.id}
          current = descend(current,workerKey(origin.runId,origin.workerId),owner.task,origin)
        }
      }
    }
    current.entries.push(patch)
  }
  // Keep the diff's next/previous navigation in the same order as the tree.
  function flatten(group:Group):Patch[] {
    return [...group.entries,...[...group.children.values()].flatMap(flatten)]
  }
  return {root,groups,changes:flatten(root)}
}

export function searchPatches(query:string) {
  const normalized = query.toLowerCase().trim().replaceAll('\\', '/')
  const terms = normalized.split(/\s+/)
  function matchesPatch(patch:Patch, commit?:Commit) {
    if (!normalized) return true
    const text = [patch.path, sources.get(workerKey(patch.runId,patch.workerId))?.terms, commit?.hash, commit?.title].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  }
  return {normalized,matchesPatch}
}

// The prototype records only paths and metadata. Patch contents stay in the bundled samples.
export function useRepository(source:Repository, view:ProjectView) {
  const [local,setLocal] = usePreference<LocalCommit[]>('commits.'+source.id, [])
  const repo = useMemo(() => ({
    ...source,
    branches:source.branches.map(b => {
      const branchCommits = local.filter(c => c.branch === b.name)
      const commits = branchCommits.map(c => ({
        ...c, files:b.changes.filter(f => c.paths.includes(f.path)),
      })).filter(c => c.files.length)
      const staged = new Set(commits.flatMap(c => c.files))
      return {
        ...b, commits:[...commits,...b.commits],
        changes:b.changes.filter(f => !staged.has(f)),
      }
    }),
  }), [source,local])
  const state = projectState(view,repo)
  const branch = state.branch.name
  const [grouping,setGrouping] = useState<Record<string,GroupMode>>({})
  const mode = grouping[branch] ?? (state.branch.changes.length > 8 ? 'folders' : 'list')
  const setMode = (mode:GroupMode) => setGrouping(old => ({...old,[branch]:mode}))
  const scope = branch + ':' + state.pane
  const [filter, setFilter] = useState({scope, value:''})
  const query = filter.scope === scope ? filter.value : ''
  const setQuery = (value:string) => setFilter({scope, value})
  const {filtered,commits,normalized,matchesPatch} = useMemo(() => {
    const {normalized,matchesPatch} = searchPatches(query)
    return {
      matchesPatch, normalized,
      commits: state.branch.commits.filter(c => c.files.some(f => matchesPatch(f,c))),
      filtered: state.branch.changes.filter(f => matchesPatch(f)),
    }
  }, [query,state.branch])
  const tree = useMemo(() => organize(filtered,mode),[filtered,mode])
  const canUndo = state.commit && local.find(c => c.branch === branch)?.hash === state.commit.hash
  function save(title:string,paths:string[]) {
    const hash = crypto.randomUUID().slice(0,7)
    const time = new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false})
    setLocal(items => [{hash,title,paths,branch,time}, ...items])
    return hash
  }
  function undo() {
    if (canUndo) setLocal(items => items.filter(c => c.hash !== state.commit?.hash))
  }
  return {...state, save, undo, canUndo, query, setQuery, normalized, ...tree, commits,matchesPatch,mode,setMode}
}
export type RepositoryState = ReturnType<typeof useRepository>

