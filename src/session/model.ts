import type { ReferenceOrigin } from './origins'
import { useEffect, useMemo, useState } from 'react'
import { scheduled, applyCommand, canRetry, checkCommandTarget, retrySnapshot, type Command } from './runtime'
import { inputsFor, planFor, proposalRequested, type PlanEdit } from './plan'
import type { Catalog } from '../studio/catalog'
import { repositories as examples, type Repository } from '../data/repositories'
import { runFiles } from '../files/runFiles'
import type { FileItem } from '../files/files'
import { runs, type Run } from '../data/runs'
import { sampleOf } from '../data/sessionSamples'
import { useRecords } from './records'
import { revisionIndex } from './revisions'
import { useExampleRecovery } from './exampleRecovery'

export type Proposal={status:'proposed'|'confirmed';original:string;title:string;requirements?:string;acceptance:string[];runIds:string[]}
export type Turn = {
  id: string
  body: string
  reference?: string
  referenceOrigin?:ReferenceOrigin
  source?: string
  answer?: string
  parentId?: string
  citedAttachmentId?:string
  localFilesOnly?:boolean
  referenceText?:string
  created?: number
  attachments?:FileItem[]
  runId?:string
  execution?:Run
  attempts?:Run[]
  proposal?:Proposal
  revise?:string
  prepared?:Run
}

export type Conversation = {
  id: string
  project: string
  projectId?:string
  title: string
  runIds: string[]
}

// Each discussion may span multiple independent requests and runs, in chronological order.
const grouped: Record<string, Pick<Conversation,'title'|'runIds'>> = {
  sources:{title:'离线协作资料整理',runIds:['sources-v1','sources']},
  harbor:{title:'第二卷大纲与人物',runIds:['lighthouse','harbor']},
  room:{title:'群聊与消息管理',runIds:['transfer','search','room']},
  notify:{title:'账户与提醒偏好',runIds:['profile','notify']},
}
const earlier = new Set(Object.values(grouped).flatMap(s => s.runIds.slice(0,-1)))
const existing: Conversation[] = runs.filter(run => !earlier.has(run.id)).map(run => ({
  id:run.id, project:run.project, ...(grouped[run.id] ?? {title:run.title,runIds:[run.id]}),
}))

// Only the prototype uses canned read-only replies. Keep these turns out of the requirement list.
function sampleAnswer(text: string, run?: Run) {
  const query = text.replace(/[？?。！!\s]+$/g, '')
  if (/^(你好|在吗|hi|hello)$/i.test(query)) {
    return run ? '在。你可以问我这次运行的进度，也可以直接选中预览里的内容，告诉我哪里需要改。' : '在。这个项目里你想先做什么？'
  }
  const progress = /(?:进度|进展)(?:如何|怎样|怎么样|到哪了|呢)?$|(?:做到哪|进行到哪)(?:一步|儿)?了?$|(?:做完|完成|跑完)了?吗$|正在做什么$/
  if (progress.test(query) && !/(增加|新增|显示|添加|优化|调整|支持|修改|删除)/.test(query)) {
    if (!run) return '这个会话还没有运行记录。'
    if (run.status === 'review') return '这次运行已结束，正在等待人工验收。你可以打开预览检查交付物。'
    if (run.status === 'done') return '这次运行已完成。' + run.workers[0].action + '。'
    if (run.status==='queued') return '这次任务正在同项目的队列里，排在第 '+run.position+' 位。'
    if (run.status==='paused') return '本次执行已暂停，恢复后会从原进度继续。'
    if (run.status==='stopped') return '本次执行已停止，可以在原需求上重试。'
    if (run.status==='failed') return '机器检查未通过。'+run.error
    if (run.status==='feedback') return '这次交付已收到反馈，可从后续修改查看新的执行情况。'
    const active = run.workers.filter(w => w.state === 'running')
    const actions = active.slice(1, 4).map(w => w.action)
    return '目前有 ' + active.length + ' 个 Worker 在运行。' + (actions.length ? '正在' + actions.join('、') + '。' : '')
  }
  if (/^(?:这次|当前|我们|你|我|之前|刚才)*(?:用的什么工作流|用的是哪个工作流|调用了什么工作流|跑的什么工作流)$/.test(query)) {
    return run ? '这次用的是「' + run.workflow + '」工作流。主控收到的原文是“' + run.workers[0].instruction + '”' : '这个会话还没有调用工作流。'
  }
}

type Binding = { repo:Repository; sessionId:string }

const executions=(turn:Turn)=>turn.execution?[...turn.attempts??[],turn.execution]:[]
function useProgress(archived:Run[]) {
  const [time,update]=useState(Date.now)
  const views=useMemo(()=>scheduled(archived,Math.max(Date.now(),time)),[time,archived])
  const active=views.some(r=>r.status==='running')
  useEffect(()=>{
    if (!active) return
    const tick=()=>{ if(!document.hidden) update(Date.now()) }
    const timer=window.setInterval(tick,1000)
    document.addEventListener('visibilitychange',tick)
    return ()=>{ clearInterval(timer); document.removeEventListener('visibilitychange',tick) }
  },[active])
  return {views,refreshClock:()=>update(Date.now())}
}

export function useConversations(catalog:Catalog) {
  const examplesState=useExampleRecovery()
  const [local, saveLocal] = useRecords<Conversation[]>('sessions', [])
  const [bindings,saveBindings] = useRecords<Binding[]>('folders',[])
  const [savedInbox, updateInbox] = useRecords<Record<string, Turn[]>>('feedback', {})
  const [accepted, setAccepted] = useRecords<string[]>('accepted-runs', [])
  const [problem,warn]=useState('')
  const repositories=useMemo(()=>[...bindings.map(b=>b.repo),...examples],[bindings])
  const projects=useMemo(()=>repositories.map(r=>r.project),[repositories])
  const sessions=useMemo(()=>{
    const opened=bindings.map(({sessionId,repo}):Conversation=>({
      id:sessionId,title:'新会话',projectId:repo.id,project:repo.project,runIds:[],
    }))
    return [...local,...opened,...existing].flatMap(session=>{
      const repo=repositories.find(r=>session.projectId ? r.id===session.projectId : r.project===session.project)
      return repo ? [{...session,projectId:repo.id,project:repo.project}] : []
    })
  },[local,bindings,repositories])
  const inbox=useMemo(()=>{
    const result:Record<string,Turn[]>={}
    for(const session of sessions) {
      const turns=savedInbox[session.id]
      if(!turns)continue
      result[session.id]=turns.filter(({execution})=>!execution ||
        (execution.sessionId===session.id && execution.projectId===session.projectId))
    }
    return result
  },[sessions,savedInbox])
  const messages=useMemo(()=>Object.values(inbox).flat(),[inbox])
  const simulated=useMemo(()=>messages.flatMap(executions),[messages])
  const {views:advanced,refreshClock}=useProgress(simulated)
  // Relations only change on a new message, retry or acceptance. Keep the
  // resulting history stable while an unrelated project's clock advances.
  const projectRecord=useMemo(()=>{
    const ordered=[...simulated].sort((a,b)=>a.submittedAt!-b.submittedAt!)
    const successors=new Map(ordered.filter(r=>r.revisionOf&&!r.retryOf).map(r=>[r.revisionOf!,r.id]))
    const retries=new Map(ordered.filter(r=>r.retryOf).map(r=>[r.retryOf!,r.id]))
    const approvals=new Set(accepted)
    const projected=new WeakMap<Run,Run>()
    return (run:Run):Run=>{
      const previous=projected.get(run)
      if(previous)return previous
      const retry=retries.get(run.id)
      const next=successors.get(run.id)
      const approved=approvals.has(run.id)
      if(!retry&&!next&&(!approved||run.status!=='review'))return run
      const action=approved?'用户已验收':'已反馈，转入下一轮需求'
      const result:Run=retry?{...run,retriedBy:retry}:{...run,status:approved||run.status==='done'?'done':'feedback',supersededBy:next,
        workers:run.workers.map(w=>w.parent?w:{...w,action})}
      projected.set(run,result)
      return result
    }
  },[simulated,accepted])
  const records=useMemo(()=>[...advanced,...examplesState.items].map(projectRecord),[advanced,projectRecord,examplesState.items])
  const list=useMemo(()=>{
    return sessions.map(session=>{
      const turns=inbox[session.id]
      if(!turns?.length) return session
      const title=session.title==='新会话' ? (turns[0].proposal?.title||turns[0].body.replace(/\s+/g,' ').slice(0,24)) : session.title
      return {...session,title,runIds:[...session.runIds,...turns.flatMap(executions).sort((a,b)=>a.submittedAt!-b.submittedAt!).map(run=>run.id)]}
    })
  },[sessions,inbox])
  const revisions=useMemo(()=>revisionIndex(list,inbox,records),[list,inbox,records])
  const attachments=useMemo(()=>{
    const map=new Map<string,FileItem[]>()
    for(const turns of Object.values(inbox)) {
      const available=new Map<string,FileItem>()
      for (const t of turns) {
        for(const f of t.attachments??[]) if(!f.localOnly) available.set(f.id,f)
        for(const run of executions(t)) {
          const ids=run.source?.attachmentIds ?? t.attachments?.map(f=>f.id) ?? []
          map.set(run.id,ids.flatMap(id=>available.get(id)??[]))
        }
      }
    }
    return map
  },[inbox])
  const fileCache=useMemo(()=>new WeakMap<Run,Map<string|undefined,FileItem[]>>(),[attachments])
  const filesFor=useMemo(()=>{
    const index=new Map(records.map(r=>[r.id,r]))
    return (runId:string,workerId?:string)=>{
      const current=index.get(runId)
      if(!current)return []
      let cache=fileCache.get(current)
      if(!cache) {
        cache=new Map()
        fileCache.set(current,cache)
      }
      const existing=cache.get(workerId)
      if(existing)return existing
      const files=runFiles(current,attachments.get(runId),workerId)
      cache.set(workerId,files)
      return files
    }
  },[records,attachments,fileCache])
  function create(project:string) {
    const id=crypto.randomUUID()
    const projectId=repositories.find(r=>r.project===project)?.id
    if(!projectId)return ''
    try { saveLocal(all=>[{id,projectId,project,title:'新会话',runIds:[]}, ...all]) }
    catch { warn('未能创建会话，请检查浏览器的本地存储空间。');return '' }
    return id
  }
  function createProject(repo:Repository) {
    const sessionId=crypto.randomUUID()
    let conflict=false
    try {
      saveBindings(latest=>{
        conflict=latest.some(b=>b.repo.project.toLowerCase()===repo.project.toLowerCase())
        if(conflict)throw new Error()
        return [{sessionId,repo},...latest]
      })
    } catch {
      throw new Error(conflict?'另一个窗口刚添加了同名项目，请重新选择目录。':'项目未能保存，请检查浏览器的本地存储权限。')
    }
    return sessionId
  }
  function addTurn(id:string, turn:Omit<Turn,'id'>,explicitRequirement=false,revise?:string) {
    const session=list.find(s=>s.id===id)
    if (!session) throw new Error('当前会话不可用，草稿已保留。')
    const source = records.find(run => run.id === turn.source)
    let item:Turn={...turn,revise,id:crypto.randomUUID(),created:Date.now(),
      answer:explicitRequirement || turn.parentId || revise || turn.attachments?.length ? undefined : sampleAnswer(turn.body,source)}
    const uploads=(turn.attachments??[]).filter(f=>!f.localOnly)
    if(turn.attachments?.length && !uploads.length && turn.localFilesOnly) {
      item.answer='文件已保存在本机会话中，仅供预览。'
      item.attachments=turn.attachments.map(f=>({...f,messageId:item.id}))
    }
    if (!item.answer) {
      item=planFor({turn:item,session,catalog,records,accepted,inputs:inputsFor(item,inbox[id]??[]),
        defer:proposalRequested(turn.body)})
    }
    // Keep the requirement, upload references and its immutable dispatch snapshot together.
    try { updateInbox(latest=>({...latest,[id]:[...latest[id]??[],item]})) }
    catch { throw new Error('本地保存失败，请检查浏览器的存储空间。草稿和附件仍保留。') }
    return item
  }
  function editTurn(id:string,turnId:string,cb:(turn:Turn,all:Record<string,Turn[]>)=>Turn) {
    updateInbox(all=>{
      if(!all[id]?.some(t=>t.id===turnId))throw new Error('找不到原需求，请重新打开会话。')
      return {...all,[id]:all[id].map(t=>t.id===turnId?cb(t,all):t)}
    })
  }
  function saveProposal(id:string,turnId:string,edit:PlanEdit,defer=false) {
    const session=list.find(s=>s.id===id)
    if(!session)throw new Error('当前会话不可用。')
    let result:Run|undefined
    editTurn(id,turnId,(turn,all)=>{
      if(turn.execution) {
        result=turn.execution
        return turn
      }
      if(!turn.prepared||!edit.requirements.trim()||!edit.title.trim()||!edit.acceptance.length)
        throw new Error('请补充任务名称、执行要求和验收条件。')
      const item=planFor({turn,session,catalog,records,accepted,edit,inputs:inputsFor(turn,all[id]),defer})
      result=item.execution??item.prepared
      return item
    })
    return result!
  }
  function changeRun(run:Run,edit:(turn:Turn,raw:Run,current:Run,now:number)=>Turn) {
    if(!run.sessionId||!run.source)return false
    try {
      editTurn(run.sessionId,run.source.messageId,(turn,all)=>{
        const raw=turn.execution
        if(!raw||raw.id!==run.id)throw new Error('该运行已进入下一轮，请查看最新记录。')
        const now=Date.now()
        const current=scheduled(Object.values(all).flat().flatMap(executions)
          .filter(r=>r.projectId===run.projectId),now).find(r=>r.id===run.id)
        if(!current)throw new Error('此运行已不在当前项目中，请刷新项目记录。')
        return edit(turn,raw,current,now)
      })
      return true
    } catch (err) {
      warn(err instanceof Error && !(err instanceof DOMException)?err.message:'状态未保存，请检查本地存储空间。')
      return false
    }
  }
  function control(run:Run,kind:Command,workerId?:string,text?:string) {
    if(run.submittedAt==null&&kind==='replace-worker'&&workerId) {
      try {return examplesState.replace(run.id,workerId)}
      catch {warn('无法保存替换记录，请检查本地存储。');return false}
    }
    return changeRun(run,(turn,raw,current,now)=>{
      checkCommandTarget(run,current,workerId)
      return {...turn,execution:applyCommand(raw,current,kind,now,workerId,text)}
    })
  }
  function retry(run:Run) {
    let result:Run|undefined
    const saved=changeRun(run,(turn,raw,current,now)=>{
      if(!canRetry(current))throw new Error('当前运行不能重试。')
      const next=retrySnapshot(raw,now,'run-'+crypto.randomUUID())
      result=next
      return {...turn,runId:next.id,execution:next,attempts:[...turn.attempts??[],raw],
        proposal:turn.proposal && {...turn.proposal,runIds:[...turn.proposal.runIds,next.id]}}
    })
    return saved?result:undefined
  }
  function continueExample(run:Run) {
    const owner=list.find(s=>s.runIds.includes(run.id))
    if(!owner||run.submittedAt!=null)return
    try { return addTurn(owner.id,{body:sampleOf(run).request,reference:'示例 / '+run.title,source:run.id},true).execution }
    catch(err){warn(err instanceof Error?err.message:'无法开始预演')}
  }
  function accept(run:Run) {
    if(run.status!=='review')return
    try { setAccepted(ids=>ids.includes(run.id)?ids:[...ids,run.id]) }
    catch { warn('验收结果未保存，请检查浏览器的本地存储空间。') }
  }
  return {list,inbox,revisions,create,createProject,projects,repositories,filesFor,addTurn,records,refreshClock,accept,accepted,saveProposal,control,retry,continueExample,exampleRuns:examplesState.items,problem,dismiss:()=>warn(''),
    forRun:(run:Run)=>list.find(item=>item.runIds.includes(run.id))!}
}
export type ConversationStore = ReturnType<typeof useConversations>


