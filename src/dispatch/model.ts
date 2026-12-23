import type { EntryFocus } from '../session/origins'
import { useEffect, useMemo } from 'react'
import { tools, workflowRoute, workflowViews, type Navigate, type WorkflowView } from '../workspace/tools'
import { fromHash, home, pageHash, usePages, type Location } from '../shell/pages'
import type { Entry } from '../knowledge/entries'
import type { ConversationStore } from '../session/model'
import { runs, type Run } from '../data/runs'
import { useObservation } from './useObservation'
import { incidents } from './incidents'
import { usePreference } from '../shared/preferences'
import { projectHash, repositoryFor, type ProjectView, type Review } from '../project/changes'

export type Filter = Run['status'] | 'all'
export const labels:Record<Filter,string> = {
  running:'运行中', review:'待验收', done:'已完成', all:'全部', queued:'排队中',
  paused:'已暂停', failed:'未通过', stopped:'已停止', feedback:'已反馈',
}
export const projects = [...new Set(runs.map(item => item.project))]

export function clock(seconds: number) {
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map(n => String(n).padStart(2, '0')).join(':')
}

export function useMonitor(store: ConversationStore,paused:Record<string,boolean>={}) {
  const [deskHomes,updateHomes]=usePreference<string[]>('project-home-desks',[])
  const {history,setHistory,newPage,pageId,pages}=usePages(store)
  const { stack, index } = history
  const location = stack[index]
  const { project, nodeId, runId, sessionId, workspace, review, tool, item, workflowView, definition } = location
  const currentFlow = tool==='workflows' ? item : undefined
  const repo = store.repositories.find(item => item.id === workspace?.id)
  const session = store.list.find(item => item.id === sessionId)
  const observation=useObservation(store,pageId,!!paused[pageId],!session&&!workspace&&!tool,pages.tabs.map(t=>t.id))
  const {records}=observation.view
  const issues=useMemo(()=>incidents(records),[records])
  const scoped=useMemo(()=>project?records.filter(item=>project===item.project):records,[records,project])
  const run = records.find(item => item.id === runId) ?? store.records.find(item=>item.id===runId)
    ?? scoped.find(item=>item.id===session?.runIds.at(-1)) ?? scoped[0] ?? records[0] ?? runs[0]
  const filter:Filter = location.filter === 'all' ? 'all' : run.status
  const filtered = scoped.filter(item => filter === 'all' || item.status === filter)
  const worker = run.workers.find(item => item.id === nodeId)
  const matching=location.issues&&worker?issues.filter(i=>i.run.id===run.id&&(i.worker?.id??i.run.workers[0].id)===worker.id):[]
  const focusedIssue=matching.find(i=>i.id===location.issueId)??matching.find(i=>i.delivery===location.issueRound)??matching[0]
  const returnList=location.issues?location.returnList:!session&&!tool&&!workspace?{runId,filter,nodeId,project}:undefined

  function visit(next: Location) {
    if(!next.sessionId&&!next.workspace&&!next.tool&&paused[pageId]&&!records.some(record=>record.id===next.runId))observation.refreshOnce()
    if (next.workspace && workspace && projectHash(next.workspace) === projectHash(workspace)) return
    if (next.issues===location.issues && next.issueId===location.issueId && next.issueRound===location.issueRound && next.showResult===location.showResult && next.tool === tool && next.item === item && next.workflowView === workflowView && next.definition === definition && next.comparison===location.comparison &&
      !workspace && !next.workspace && next.sessionId === sessionId && next.review === review && next.focusEntry===location.focusEntry && next.focusTurnId===location.focusTurnId && next.parentId === location.parentId && next.citation === location.citation &&
      next.runId === runId && next.nodeId === nodeId && next.filter === filter && next.project === project) return
    const kept = stack.slice(Math.max(0, index - 49), index + 1)
    setHistory({ stack: [...kept, next], index: kept.length })
  }
  function select(item: Run, nodeId?: string) {
    visit({
      runId: item.id, nodeId, issues:location.issues,issueGroup:location.issueGroup,returnList:location.returnList, project: project === item.project ? project : undefined,
      filter: !session && filter === 'all' ? 'all' : item.status,
    })
  }
  function filterBy(filter: Filter, scope = project) {
    const matches = records.filter(item => (!scope || item.project === scope) && (filter === 'all' || item.status === filter))
    if (matches.length) visit({ filter, project: scope || undefined, runId: matches.includes(run) ? run.id : matches[0].id })
  }
  useEffect(() => {
    const anchor = pageHash(location)
    if (window.location.hash !== anchor) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search + anchor)
    }
    document.title = workflowView ? '工作流 · ' + workflowViews[workflowView] : tool ? tools[tool].name : repo ? repo.project + ' · 项目概览' : session ? session.title + ' · ' + session.project : '全局调度'
    const navigate = () => visit(fromHash(store))
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [history, store.list])

  function openWorkflow(id:string,view:WorkflowView,section?:string) {
    visit({...home,...workflowRoute(id,view,section)})
  }
  const openTool:Navigate = (dest,id) => {
    if (dest==='workers' || dest==='compare') return openWorkflow(currentFlow ?? 'fullstack',dest,id)
    if (dest==='workflows') return openWorkflow(id ?? currentFlow ?? 'fullstack','design')
    visit({...home,tool:dest,item:id})
  }

  return {
    store:observation.view,asOf:observation.asOf,refreshOnce:observation.refreshOnce,notice:observation.notice,
    records, issues, focusedIssue, scoped, filtered, project, filter, run, worker, select, filterBy, session, workspace, review, repo,
    diagnosing:!!location.issues,issueGroup:location.issueGroup??'initial',
    locate:(item:Run,workerId?:string)=>{
      if(paused[pageId])observation.refreshOnce()
      visit({...home,runId:item.id,nodeId:workerId,filter:item.status})
    },
    diagnose:(item?:Run,workerId?:string,issueId?:string)=>visit({...home,runId:item?.id??runId,nodeId:workerId,issues:true,
      issueGroup:location.issues?location.issueGroup:crypto.randomUUID(),
      issueId,issueRound:issueId?issues.find(i=>i.id===issueId)?.delivery:undefined,returnList}),
    closeIssues:()=>visit(returnList??{...home,runId,filter:run.status}),
    newPage,pageId,pages,
    tool, item, openTool, openWorkflow, workflowView, definition, comparison:location.comparison, showResult:location.showResult, projects:observation.view.projects,
    parentId:location.parentId, citation:location.citation, focusTurnId:location.focusTurnId, focusEntry:location.focusEntry,
    citeEntry:(sessionId:string,citation:Entry)=> visit({
      sessionId,citation,filter:'all',runId:store.list.find(s=>s.id===sessionId)?.runIds.at(-1) ?? home.runId,
    }),
    consumeParent:() => {
      const updated = stack.slice()
      updated[index] = {...location,parentId:undefined,citation:undefined}
      setHistory({stack:updated,index})
    },
    appendChild: (sessionId:string, parentId:string, run?:Run) => visit({
      sessionId,parentId,filter:'all',runId:run?.id ?? store.list.find(s=>s.id===sessionId)?.runIds.at(-1) ?? home.runId,
    }),
    deskHomes, toggleDeskHome:(id:string)=>updateHomes(old=>old.includes(id)?old.filter(key=>key!==id):[...old,id]),
    openProject: (projectName:string, branch?:string) =>{
      const id=repositoryFor(projectName,store.repositories).id
      visit({ ...home, workspace:{ id, branch,section:branch?'git':deskHomes.includes(id)?'desk':undefined } })
    },
    browse: (view:ProjectView) => visit({ ...home, workspace:view }),
    openSession: (sessionId: string, source?: Run,focusTurnId?:string,focusEntry?:EntryFocus) => sessionId && visit({
      runId: source?.id ?? store.list.find(s => s.id === sessionId)?.runIds.at(-1) ?? runId,
      sessionId, filter:'all',focusTurnId,focusEntry,
    }),
    discuss: (source: Run, review?: Review) => {
      const owner=store.forRun(source)
      if(owner)visit({ sessionId:owner.id, runId: source.id, filter:'all', review,showResult:true })
    },
    reset: () => visit({...home,runId:records.find(r=>r.status==='running')?.id??records[0].id}),
    inspect: (nodeId?: string) => visit({ ...location, nodeId,issueId:undefined,issueRound:undefined }),
    scopeTo: (value?: string) => {
      if(value && !records.some(r=>r.project===value)) {
        visit({...home,workspace:{id:repositoryFor(value,store.repositories).id,section:'sessions'}})
      } else filterBy('all',value || '')
    },
    back: index ? () => setHistory({ stack, index: index - 1 }) : undefined,
    forward: index < stack.length - 1 ? () => setHistory({ stack, index: index + 1 }) : undefined,
  }
}
export type Monitor = ReturnType<typeof useMonitor>

