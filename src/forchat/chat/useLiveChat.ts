import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError, errorText, request, segment } from '../api'
import type { ChatProps } from '../types'
import {useVersions} from '../delivery/useVersions'
import {encodeAttachments} from './attachments'
import {useServerDraft} from './useServerDraft'
import {
  binding, changeWork, enabled, messages, propose, record, startBody, startTask, startWork, submitDraft,
  type Base, type Card, type ChatMessage, type Receipt, type SavedWork, type StartBody,
} from './taskProtocol'

export type TaskState={
  base:Base
  work?:SavedWork
  dirty?:boolean
  card?:Card
  question?:string
  receipt?:Receipt
  issue?:string
  waiting?:boolean
  submitted?:StartBody
  uncertain?:boolean
  reasoning?:string
  generating?:boolean
}

const directory:Base={baseMode:'working-directory',baseRunId:null}
const uncertain=(error:unknown)=>!(error instanceof ApiError)||error.status<400||error.status>=500

export function useLiveChat(props:ChatProps) {
  const {session,project,active,workflows}=props
  const [shown,setShown]=useState(()=>!document.hidden)
  const versions=useVersions(project.id,active&&shown,project.acceptedRunId)
  const composer=useServerDraft(props)
  const {draft,edit}=composer
  const setBase=(base:Base)=>edit(old=>({...old,base}))
  const base=draft.base??(project.acceptedRunId?{baseRunId:project.acceptedRunId}:directory)
  const [history,setHistory]=useState<ChatMessage[]>()
  const [tasks,setTasks]=useState<Record<string,TaskState>>({})
  const [reading,load]=useState(true)
  const [failure,readError]=useState('')
  const [warning,warn]=useState('')
  const [pending,busy]=useState('')
  const [unconfirmed,verify]=useState(false)
  const [version,reload]=useState(0)
  const [changed,bound]=useState<string>()
  const locked=useRef(false)
  const synced=useRef<string|undefined>(undefined)
  const followMessage=useRef<string|undefined>(undefined)
  const fetching=useRef<ReturnType<typeof messages>|undefined>(undefined)
  const readController=useRef<AbortController|undefined>(undefined)
  const latest=useRef(props)
  const visible=useRef(false)
  useLayoutEffect(()=>{
    latest.current=props
    visible.current=active
    return ()=>{visible.current=false}
  })
  const lastUser=history?.slice().reverse().find(m=>m.role==='user')
  const workflowId=binding(session)
  const workflow=enabled(workflows,workflowId)
  const readOnly=session.archived||project.archived
  const disabled=!!pending||reading||!!failure||!history||readOnly||!!changed||!composer.ready||composer.conflict
  const runs=project.runs.filter(run=>(run.sourceSessionId??run.sessionId)===session.id)
  const retryRead=()=>{if(!locked.current){reload(v=>v+1);props.refresh();versions.refresh()}}
  function baseError(base:Base) {
    if(base.baseMode==='working-directory')return project.sourceBound?'':'请从侧栏项目菜单关联文件夹，或选择已验快照。'
    if(versions.loading)return '正在读取已验快照。'
    if(versions.error)return versions.error
    if(!versions.accepted.some(v=>v.runId===base.baseRunId))return '找不到所选的已验快照，请重新选择起点。'
    return ''
  }
  function baseLabel(base:Base) {
    if(base.baseMode==='working-directory')return '当前工作目录'
    const item=versions.accepted.find(v=>v.runId===base.baseRunId)
    if(!item)return '已验快照 · '+base.baseRunId
    const label='V'+item.versionNumber
    return '已验 '+label+(item.title&&item.title.trim().toUpperCase()!==label?' · '+item.title:'')
  }
  function baseChoices(current:Base,select:(base:Base)=>void) {
    return [
      {label:'当前工作目录',key:'working-directory',disabled:!project.sourceBound,selected:!current.baseRunId,action:()=>select(directory)},
      ...versions.accepted.map(v=>({
        key:v.runId,label:baseLabel({baseRunId:v.runId}),selected:v.runId===current.baseRunId,
        action:()=>select({baseRunId:v.runId}),
      })),
    ]
  }
  useEffect(()=>{if(changed===workflowId)bound(undefined)},[changed,workflowId])
  // The workspace heartbeat owns polling. Reconcile once on return and
  // after a changed server revision, never during a message/draft/start chain.
  useEffect(()=>{
    function visibility() {
      if(document.hidden)readController.current?.abort()
      setShown(!document.hidden)
    }
    visibility()
    document.addEventListener('visibilitychange',visibility)
    return ()=>{
      document.removeEventListener('visibilitychange',visibility)
      readController.current?.abort()
      synced.current=undefined
    }
  },[active])
  const revision=JSON.stringify([session.id,session.raw.updatedAt??session.raw.updated_at,session.raw.thinkingRevision,version,
    (project.raw.maintenance as {workRevision?:number}|undefined)?.workRevision])
  useEffect(()=>{
    if(!active||!shown||document.hidden) {
      synced.current=undefined
      return
    }
    if(locked.current||pending||synced.current===revision)return
    let stale=false
    load(true)
    const fetchMessages=async()=>{
      if(fetching.current)await fetching.current.catch(()=>{})
      if(stale||document.hidden||locked.current)return
      const controller=new AbortController()
      readController.current=controller
      const task=messages(session.id,controller.signal)
      fetching.current=task
      try {
        const {items,work}=await task
        if(stale||controller.signal.aborted)return
        synced.current=revision
        setHistory(items)
        const follow=followMessage.current
        if(follow) {
          const receipt=work[follow]?.receipt
          if(receipt&&visible.current)latest.current.openRun(receipt.id,'graph')
          if(receipt||work[follow]?.question||items.some(m=>m.replyTo===follow||m.id===follow&&m.workError))
            followMessage.current=undefined
        }
        if(project.capabilities?.savedWork) setTasks(old=>{
          const next:Record<string,TaskState>={...work}
          for(const [id,state] of Object.entries(old)) {
            const current=work[id]
            if(!current&&!state.work||state.dirty||state.uncertain&&current?.work.status==='ready')next[id]=state
          }
          return next
        })
        readError('')
      }catch(error) {
        if(!stale&&!controller.signal.aborted)readError(errorText(error))
      }finally{
        if(fetching.current===task)fetching.current=undefined
        if(!stale&&!controller.signal.aborted)load(false)
      }
    }
    queueMicrotask(fetchMessages)
    return ()=>{stale=true}
  },[session.id,active,shown,revision,!!pending])
  async function lock(label:string,action:()=>Promise<void>) {
    if(locked.current)return
    locked.current=true
    busy(label)
    warn('')
    try {await action()}
    catch(e){warn(errorText(e))}
    finally {locked.current=false;busy('')}
  }
  async function changeBinding(id:string) {
    if(readOnly||pending||id===workflowId||!enabled(workflows,id))return
    await lock('正在更新工作流',async()=>{
      const result=await request('/sessions/'+segment(session.id),{
        method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({workflow_id:id}),
      })
      const item=await result.json()
      if(item?.workflow_id!==id)throw Error('服务端未确认工作流绑定，请稍后重试。')
      bound(id)
      latest.current.refresh()
    })
  }
  function save(id:string,state:TaskState) {setTasks(old=>({...old,[id]:state}))}

  async function persist(id:string,state:TaskState) {
    if(!state.work||!state.card||!state.dirty&&state.work.status!=='blocked')return state
    const work=await changeWork(project.id,state.work,state.card,state.base)
    const next={...state,work,dirty:false,issue:undefined}
    save(id,next)
    latest.current.refresh()
    return next
  }
  function saveProposal(id:string,done:()=>void) {
    const state=tasks[id]
    if(!state?.work){done();return}
    void lock('正在保存提议',async()=>{await persist(id,state);done()})
  }
  function cancel(id:string) {
    const state=tasks[id],saved=state?.work
    if(!saved||saved.status!=='queued')return
    void lock('正在撤回排队',async()=>{
      const work=await changeWork(project.id,saved)
      save(id,{base:state.base,work})
      latest.current.refresh()
    })
  }
  async function launch(id:string,state:TaskState) {
    const card=state.card
    if(!card)return
    const current=latest.current
    if((!state.work&&binding(current.session)!==card.workflowId)||!enabled(current.workflows,card.workflowId)) {
      save(id,{...state,issue:'会话的工作流已变更或不可用，请重新整理提议。'})
      return
    }
    if(current.project.activeRunId&&!state.uncertain&&!state.work) {
      save(id,{...state,waiting:true,issue:'同项目仍有任务在执行。当前提议尚未提交，待前一轮结束后可手动启动。'})
      current.refresh()
      return
    }
    state=await persist(id,state)
    const submitted=state.work?undefined:state.submitted??startBody(card,state.base)
    busy('正在提交任务')
    let receipt:Receipt
    try {
      if(state.work){
        const follow=!draft.base&&(state.base.baseMode?!project.acceptedRunId:state.base.baseRunId===project.acceptedRunId)
        const result=await startWork(project.id,state.work,follow)
        if(result.queued){
          save(id,{...state,work:{...state.work,status:'queued',position:result.position,follow}})
          latest.current.refresh()
          return
        }
        receipt=result
      }else receipt=await startTask(project.id,submitted!)
    } catch(error) {
      const issue=errorText(error)
      const waiting=/正在运行|已有.*任务|等待.*归档|在跑|已在运行|项目忙/.test(issue)
      save(id,{...state,submitted,waiting,uncertain:uncertain(error),issue})
      latest.current.refresh()
      return
    }
    save(id,{base:state.base,card,receipt,reasoning:state.reasoning,work:state.work&&{...state.work,status:'started',runId:receipt.id}})
    latest.current.refresh()
    if(visible.current&&latest.current.session.id===session.id)latest.current.openRun(receipt.id,'graph')
  }
  async function prepare(items:ChatMessage[],id:string,origin:Base,defer:boolean,source?:ChatProps['citation']) {
    const state:TaskState={base:origin}
    save(id,{...state,generating:true})
    busy('正在分析消息')
    let result
    const links=project.capabilities?.workLinks&&source?.runId?
      (source.parentWork?{parentWork:source.parentWork}:{revisionOf:source.runId}):{}
    try {result=await propose(project,session,items,id,origin,links)}
    catch(error) {save(id,{...state,issue:errorText(error)});return}
    state.work=result.work
    state.reasoning=result.reasoning
    if(result.status==='needs_input') {
      save(id,{...state,question:result.question})
      return
    }
    state.card=result.card
    save(id,state)
    if(!defer)await launch(id,state)
  }
  function send() {
    if(disabled||unconfirmed||!history||(!draft.text.trim()&&!draft.files.length))return
    if(!composer.agent){
      if(!workflow)return warn('会话绑定的工作流未启用，请先切换工作流。')
      const invalid=baseError(base)
      if(invalid)return warn(invalid)
    }
    const text=draft.text.trim()
    const source=draft.citation
    const reference=source?.element?'网页元素引用':source?.parentWork?'给该需求添加子需求，负责人 '+source.parentWork.workerId:
      source?.runId?'反馈来源运行 '+source.runId:'文件引用'
    const selected=source?.element
    const userText=source?[reference,selected?[selected.source,selected.selector,selected.label,
      selected.width+' × '+selected.height+' px',selected.style].filter(Boolean).join('\n'):source.text,text].filter(Boolean).join('\n\n'):text
    void lock('正在保存消息',async()=>{
      let saved:ChatMessage
      const submission=await composer.submission()
      const delegated=!!submission&&project.capabilities?.submitDraft===true
      try {saved=delegated?await submitDraft(session,submission,composer.agent):
        await record(session.id,userText,await encodeAttachments(draft.files),history,submission)}
      catch(error){
        if(uncertain(error))verify(true)
        throw error
      }
      const items=history.some(item=>item.id===saved.id)?history:[...history,saved]
      setHistory(items)
      composer.submitted()
      if(delegated){
        followMessage.current=saved.id
        reload(n=>n+1)
      }
      latest.current.refresh()
      if(!delegated)await prepare(items,saved.id,base,false,source)
    })
  }
  function regenerate(id:string) {
    if(!history||disabled||id!==lastUser?.id)return
    if(!workflow)return warn('请先选择可用工作流。')
    const invalid=baseError(base)
    if(invalid)return warn(invalid)
    void lock('正在分析消息',()=>prepare(history,id,base,true))
  }
  function start(id:string) {
    const state=tasks[id]
    if(!state?.card||state.receipt||disabled||!state.work&&id!==lastUser?.id&&!state.uncertain)return
    const invalid=baseError(state.base)
    if(invalid&&!state.uncertain)return warn(invalid)
    void lock('正在提交任务',()=>launch(id,state))
  }
  function update(id:string,change:Partial<Card>,origin?:Base) {
    const state=tasks[id]
    if(disabled||!state?.card||state.receipt||state.uncertain)return
    save(id,{work:state.work,reasoning:state.reasoning,dirty:true,base:origin??state.base,card:{...state.card,...change}})
  }
  return {
    history,draft,edit,tasks,lastUser,warning,warn,reading,failure,pending,disabled,runs,retryRead,readOnly,unconfirmed,
    composer,acknowledge:(retain:boolean)=>{verify(false);warn('');if(!retain)composer.restoreServer()},
    versions,base,baseLabel,baseChoices,baseError,setBase,workflow,workflowId,changeBinding,changed,
    send,start,update,regenerate,saveProposal,cancel,
  }
}
export type ChatState=ReturnType<typeof useLiveChat>
