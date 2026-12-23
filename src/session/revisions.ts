import type { Run } from '../data/runs'
import type { Conversation, Turn } from './model'

export type FollowUp={
  key:string
  title:string
  turnId?:string
  run?:Run
}

// A feedback message owns at most one link, even if the work was retried.
// The original run remains reachable from the retry history.
export function revisionIndex(sessions:Conversation[],inbox:Record<string,Turn[]>,records:Run[]) {
  const links=new Map<string,FollowUp[]>()
  const byId=new Map(records.map(run=>[run.id,run]))
  for(const session of sessions) {
    const local=new Set(session.runIds)
    function link(parent:string,record:FollowUp) {
      if(!local.has(parent)||!byId.has(parent))return
      const prior=links.get(parent)??[]
      prior.push(record)
      links.set(parent,prior)
    }
    for(const id of session.runIds) {
      const run=byId.get(id)
      if(!run?.revisionOf||run.retryOf||run.submittedAt!=null)continue
      link(run.revisionOf,{key:'run-'+id,title:run.title,run})
    }
    for(const turn of inbox[session.id]??[]) {
      const parent=turn.revise??turn.execution?.revisionOf
      if(!parent||turn.answer)continue
      const run=turn.runId&&local.has(turn.runId)?byId.get(turn.runId):undefined
      if(!run&&turn.proposal?.status!=='proposed')continue
      link(parent,{key:turn.id,title:turn.proposal?.title||turn.body,turnId:turn.id,run})
    }
  }
  return links
}
