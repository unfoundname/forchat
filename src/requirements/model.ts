import { useMemo } from 'react'
import { sampleOf } from '../data/sessionSamples'
import type { Repository, Patch } from '../data/repositories'
import { runs as examples, instanceState, type Run, type Worker } from '../data/runs'
import type { Conversation, ConversationStore, Turn } from '../session/model'

export type Stage = Run['status'] | Worker['state'] | 'pending' | 'proposed' | 'checking'
export const stages: Record<Stage,string> = {
  proposed:'待确认', pending:'待派发', queued:'排队中', running:'运行中', waiting:'等待中',
  paused:'已暂停', checking:'机器检查', failed:'未通过', stopped:'已停止', review:'待验收', feedback:'已反馈', done:'已完成',
}

export function runStage(run: Run): Stage {
  if (run.supersededBy&&run.status!=='done') return 'feedback'
  return run.status === 'running' && run.phase === 'checking' ? 'checking' : run.status
}

function workerStage(run: Run, worker: Worker): Stage {
  if (!worker.parent) return runStage(run)
  return instanceState(run,worker)
}

export type FileRef = { patch:Patch; branch:string; commit?:string; title?:string }

export interface Need {
  id:string
  title:string
  stage:Stage
  owner:Conversation
  run?:Run
  worker?:Worker
  turn?:Turn
  attempts?:Run[]
  parentId?:string
  children:Need[]
  ancestors:Need[]
  size:number
  files:FileRef[]
  search:string
}

export const turnId = (id:string) => 'request-' + id
// Existing bookmarks use the original worker IDs for bundled projects.
const historical = new Map(examples.map(run => [run.id, new Set(run.workers.map(w => w.id))]))
const instanceId = (run:string, worker:string) => 'instance:' + encodeURIComponent(run) + ':' + encodeURIComponent(worker)

/** The parent relationship is independent of conversational context. A new message
 * starts a separate root unless the user or dispatcher links a parent explicitly. */
export function buildForest(sessions:Conversation[], runs:Run[], inbox:ConversationStore['inbox'], repo:Repository) {
  const owners = new Map(sessions.flatMap(s => s.runIds.map(id => [id,s] as const)))
  const byId = new Map<string,Need>()
  const byWorkerId = new Map<string,Need>()
  const instances = new Map<string,Map<string,Need>>()
  const forWorker = (runId:string,workerId:string) => instances.get(runId)?.get(workerId)
  const roots:Need[] = []
  const insert = (entry:Omit<Need,'children'|'ancestors'|'files'|'search'|'size'>) => {
    const node:Need = {...entry,children:[],ancestors:[],size:1,files:[],search:''}
    byId.set(entry.id,node)
    return node
  }

  const records = new Map(runs.map(run => [run.id,run]))
  const turns = new Map<string,Turn>()
  const previous = new Map<string,Run[]>()
  const replaced = new Set<string>()
  for (const owner of sessions) for (const turn of inbox[owner.id] ?? []) {
    if (turn.answer && !turn.proposal) continue
    const order = new Set(turn.proposal?.runIds)
    for (const run of [...(turn.attempts ?? []),turn.execution]) {
      if (!run) continue
      if (!records.has(run.id)) records.set(run.id,run)
      order.add(run.id)
    }
    if (turn.runId) order.add(turn.runId)
    for (const id of order) {
      owners.set(id,owner)
      turns.set(id,turn)
    }
    const latest = turn.execution?.id ?? turn.runId ?? [...order].at(-1)
    if (!latest) continue
    const past = [...order].flatMap(id => {
      const run=records.get(id)
      return run && id !== latest ? [run] : []
    })
    if (past.length) previous.set(latest,past)
    for (const run of past) replaced.add(run.id)
  }

  // A worker ID alone is only a safe lookup when it identifies one instance.
  const counts = new Map<string,number>()
  const active:Run[] = []
  for (const run of records.values()) {
    if (run.projectId ? run.projectId !== repo.id : run.project !== repo.project) continue
    for (const worker of run.workers) counts.set(worker.id,(counts.get(worker.id) ?? 0)+1)
    const owner = owners.get(run.id)
    if (owner && (!run.sessionId || run.sessionId === owner.id) && !replaced.has(run.id)) active.push(run)
  }
  for (const run of active) {
    const owner = owners.get(run.id)!
    const turn = turns.get(run.id)
    const workers = new Map(run.workers.map(w => [w.id,w]))
    const index = new Map<string,Need>()
    instances.set(run.id,index)
    for (const worker of run.workers) {
      if (worker.auxiliary) continue
      const root = !worker.parent
      const legacy = historical.get(run.id)?.has(worker.id)
      const fallback = instanceId(run.id,worker.id)
      const id = (root ? (turn ? turnId(turn.id) : run.requestId) : undefined)
        ?? worker.requirementId ?? (legacy || counts.get(worker.id) === 1 ? worker.id : fallback)
      const node = insert({
        id:byId.has(id) ? fallback : id, title:root ? run.title : worker.task, stage:workerStage(run,worker),
        owner,run,worker,attempts:root ? previous.get(run.id) : undefined,
      })
      index.set(worker.id,node)
      if (counts.get(worker.id) === 1) byWorkerId.set(worker.id,node)
      // A retry replaces the visible breakdown. Old links still lead to its history.
      for (const attempt of node.attempts ?? []) {
        instances.set(attempt.id,new Map(attempt.workers.filter(w=>!w.auxiliary).map(w=>[w.id,node])))
      }
    }
    for (const node of index.values()) {
      let parent = workers.get(node.worker!.parent ?? '')
      // Imported data may contain a malformed chain of helper nodes.
      for (let i = 0; parent?.auxiliary && i < workers.size; i++) parent = workers.get(parent.parent ?? '')
      node.parentId = parent && index.get(parent.id)?.id
    }
  }
  for (const owner of sessions) {
    for (const turn of inbox[owner.id] ?? []) {
      if (turn.answer && !turn.proposal) continue
      const parent = turn.parentId && byId.get(turn.parentId)
      const id=turnId(turn.id)
      const parentId=parent && parent.owner.id === owner.id ? parent.id : undefined
      const dispatched=byId.get(id)
      const title=turn.proposal?.title || turn.body || dispatched?.title || '附件需求'
      if (dispatched) Object.assign(dispatched,{turn,parentId,title})
      else insert({id,title,stage:turn.proposal?.status==='proposed'?'proposed':'pending',owner,turn,parentId})
    }
  }
  for (const node of byId.values()) {
    const parent = node.parentId && byId.get(node.parentId)
    if (parent) parent.children.push(node)
    else roots.push(node)
  }

  for (const branch of repo.branches) {
    for (const patch of branch.changes) forWorker(patch.runId,patch.workerId)?.files.push({branch:branch.name,patch})
    for (const change of branch.commits) for (const patch of change.files) {
      forWorker(patch.runId,patch.workerId)?.files.push({patch,branch:branch.name,commit:change.hash,title:change.title})
    }
  }
  function finish(node:Need, path:Need[]) {
    node.ancestors = path
    const {worker,run,turn,owner} = node
    node.search = [
      node.title,worker?.name,worker?.task,worker?.instruction,worker?.action,node.id,
      turn?.body,turn?.proposal?.original,turn?.proposal?.requirements,
      ...(turn?.proposal?.acceptance ?? []),...(worker?.checks ?? []),
      turn?.reference,owner.title,run?.workflow,...path.map(p => p.title),
      run && !node.parentId && sampleOf(run)?.request,...(turn?.attachments??[]).map(file=>file.name),
      ...node.files.flatMap(f => [f.patch.path, f.commit, f.title, f.branch]),
    ].filter(Boolean).join(' ').toLowerCase()
    for (const child of node.children) {
      finish(child, [...path,node])
      node.size += child.size
      node.files.push(...child.files)
    }
  }
  roots.forEach(root => finish(root,[]))
  roots.sort((a,b) => (b.turn?.created ?? 0)-(a.turn?.created ?? 0) ||
    Number(b.stage === 'running')-Number(a.stage === 'running'))
  const groups = [...byId.values()].filter(node => node.children.length)
  return {byId, byWorkerId, forWorker, roots, groups, sessions}
}

export type Forest = ReturnType<typeof buildForest>

export function useForest(store:ConversationStore, repo:Repository, session?:Conversation) {
  return useMemo(() => {
    const sessions = session ? [session] : store.list.filter(s => s.projectId ? s.projectId === repo.id : s.project === repo.project)
    return buildForest(sessions,store.records,store.inbox,repo)
  },[store.list,store.records,store.inbox,repo,session])
}

export function filterForest(forest:Forest, text:string, status:string, owner:string, root='') {
  const query = text.trim().toLowerCase()
  if (!query && !status && !owner && !root) return
  const terms = query.split(/\s+/)
  const matched = new Set<string>(), visible = new Set<string>()
  for (const node of forest.byId.values()) {
    if (root && (node.ancestors[0] ?? node).id !== root) continue
    if (status && status !== node.stage || owner && owner !== node.owner.id || !terms.every(term=>node.search.includes(term))) continue
    matched.add(node.id)
    visible.add(node.id)
    node.ancestors.forEach(p => visible.add(p.id))
  }
  return {matched,visible}
}

