import { useEffect, useRef, useState } from 'react'
import { CircleStop, Ellipsis, MessageSquarePlus, Pause, Play, Replace, RotateCcw, Send, X } from 'lucide-react'
import { Dialog, IconButton, Menu } from '../../shared/ui'
import { menuFor, type ContextAction } from '../../shared/context'
import { errorText } from '../api'
import { available, submitCommand, type Action, type Target } from './commandProtocol'
import './Commands.css'

export type CommandProps=Target & {
  onRefresh:()=>void; onRetry:(id:string)=>void; onReplace:(oldId:string,newId:string)=>void; disabled:boolean
}

// Reuse the same server idempotency key after a dropped retry response,
// even if the user changed projects and came back. Never store it on disk.
const retryKeys=new Map<string,string>()
// A successful retry can be visible in more than one surface. Hold the
// action until this exact server record is replaced by a refreshed inventory.
const acknowledged=new WeakSet<object>()

export function RunCommands(props:CommandProps) {
  return <Controls key={JSON.stringify([props.projectId,props.run.id])} {...props}/>
}

function Controls(props:CommandProps) {
  const {disabled,run,worker,executor,projectId}=props
  const [writing,open]=useState<'message'|'direct'>()
  const [recipient,bind]=useState<{id:string;delivery?:number}>()
  const key=useRef('')
  const [text,edit]=useState('')
  const [busy,setBusy]=useState(false)
  const [feedback,setFeedback]=useState<{error:boolean;text:string}>()
  const inFlight=useRef<AbortController|undefined>(undefined)
  const input=useRef<HTMLTextAreaElement>(null)
  const latest=useRef(props)
  latest.current=props
  const record=run.raw??run
  const blocked=busy||disabled||acknowledged.has(record)
  useEffect(()=>()=>{inFlight.current?.abort()},[])
  useEffect(()=>{
    if(writing)input.current?.focus({preventScroll:true})
  },[writing])
  async function submit(action:Action) {
    if(inFlight.current||latest.current.disabled||acknowledged.has(record))return
    if(!available(latest.current,action)||latest.current.executor!==executor||
      ((action==='replace'||action==='stopWorker'||action==='direct')&&latest.current.worker?.id!==worker?.id)) {
      setFeedback({text:'操作对象已变化，请重新选择。',error:true})
      return
    }
    const cancel=new AbortController()
    inFlight.current=cancel
    setBusy(true);setFeedback(undefined)
    const retryKey=JSON.stringify([projectId,run.id])
    const subject=(action==='stopWorker'||action==='replace'||action==='direct')&&worker
      ?'实例 '+worker.id+(worker.delivery?' · 第 '+worker.delivery+' 轮':'')+'　':''
    try {
      let value=text
      if(action==='retry') {
        if(!retryKeys.has(retryKey))retryKeys.set(retryKey,crypto.randomUUID())
        value=retryKeys.get(retryKey)!
      }
      const result=await submitCommand({...props,requestId:key.current||undefined},action,value,cancel.signal)
      if(cancel.signal.aborted)return
      if(result.retryId) {
        acknowledged.add(record)
        retryKeys.delete(retryKey)
      }
      if(action==='message'||action==='direct'){open(undefined);edit('');key.current=''}
      setFeedback({text:subject+result.note,error:false})
      if(result.replacement)latest.current.onReplace(result.replacement.old,result.replacement.next)
      if(result.retryId)latest.current.onRetry(result.retryId)
    } catch(error) {
      if(!cancel.signal.aborted)setFeedback({text:subject+errorText(error),error:true})
    } finally {
      if(!cancel.signal.aborted) {
        inFlight.current=undefined
        setBusy(false)
        latest.current.onRefresh()
      }
    }
  }
  const actions:ContextAction[]=[]
  const runActions:ContextAction[]=[]
  function compose(action:'message'|'direct'){
    bind(action==='direct'&&worker?{id:worker.id,delivery:worker.delivery}:undefined)
    key.current=crypto.randomUUID()
    open(action)
    setFeedback(undefined)
  }
  if(available(props,'direct'))actions.push({label:'给该实例追加',icon:MessageSquarePlus,action:()=>compose('direct')})
  if(available(props,'replace'))actions.push({label:'替换 Worker',icon:Replace,action:()=>void submit('replace')})
  if(available(props,'stopWorker'))actions.push({label:'停止实例',icon:CircleStop,action:()=>void submit('stopWorker')})
  if(available(props,'pause'))runActions.push({label:'暂停运行',icon:Pause,action:()=>void submit('pause')})
  if(available(props,'resume'))runActions.push({label:props.finished?'从中断处继续':executor==='interrupted'?'继续原运行':'恢复运行',icon:Play,action:()=>void submit('resume')})
  if(available(props,'message'))runActions.push({label:'追加指令',icon:MessageSquarePlus,action:()=>compose('message')})
  if(available(props,'stop'))runActions.push({label:executor==='queued'?'取消排队':'停止运行',icon:CircleStop,action:()=>void submit('stop')})
  if(available(props,'retry'))runActions.push({label:'重试原任务',icon:RotateCcw,action:()=>void submit('retry')})
  const hasWorkerAction=actions.length>0
  if(!hasWorkerAction)actions.push(...runActions)
  const menu=hasWorkerAction?runActions:actions.slice(3)
  const options=[...actions,...(hasWorkerAction?runActions:[])].map(a=>({...a,disabled:blocked}))
  const role=feedback?.error?'alert':'status'
  const messageAvailable=!!writing&&available(props,writing)&&(writing==='message'||
    !!worker&&recipient?.id===worker.id&&recipient.delivery===worker.delivery)
  if(!actions.length&&!writing&&!feedback&&!busy)return null
  return <div className="fc-run-controls">
    <div className="fc-run-actions" role="group" aria-label="运行操作" onContextMenu={e=>menuFor(e,options)}>
      {actions.slice(0,3).map(({label,icon:Icon,action})=><button key={label} className="fc-run-action"
        title={label==='替换 Worker'?'用新实例接替「'+worker?.name+'」的原任务':label==='追加指令'?'发给项目主控':label}
        disabled={blocked} onClick={action}>{Icon&&<Icon size={14}/>}{label}</button>)}
      {!!menu.length&&<Menu className="fc-run-action" label="更多运行操作" choices={menu.map(m=>({...m,disabled:blocked}))}>
        <Ellipsis size={15}/><span>运行操作</span>
      </Menu>}
    </div>
    {(busy||feedback)&&!writing&&<div className="fc-run-feedback" role={role}>
      <span>{busy?'正在提交…':feedback?.text}</span>
      {!busy&&<IconButton label="关闭操作提示" icon={X} size={13} onClick={()=>setFeedback(undefined)}/>}
    </div>}
    {writing&&<Dialog label={writing==='direct'?'给该实例追加':'向主控追加指令'} dismiss={()=>open(undefined)} className="fc-command-dialog">
      <p className="fc-command-note">{writing==='direct'?'发送给 '+recipient?.id+' · 第 '+recipient?.delivery+' 轮。由执行者决定如何处理。':
        '补充要求会进入本次运行的主控队列，不会直接发给子 Worker。'}</p>
      <textarea className="fc-command-input" ref={input} readOnly={busy} value={text} onChange={e=>{edit(e.target.value);key.current=crypto.randomUUID()}}
        aria-label="补充指令" placeholder="补充本轮任务需要注意的细节…"
        onKeyDown={e=>{
          if(e.nativeEvent.isComposing||e.keyCode===229)return
          if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)&&messageAvailable&&text.trim()){
            e.preventDefault();void submit(writing)
          }
        }}/>
      {feedback&&<p role={role}>{feedback.text}</p>}
      <footer>
        <span>{!messageAvailable?'运行状态已变化，可复制内容后继续讨论。':'Ctrl + Enter 发送'}</span>
        <button className="fc-submit-command" disabled={blocked||!messageAvailable||!text.trim()}
          onClick={()=>void submit(writing)}><Send size={14}/>{busy?'正在发送':'发送指令'}</button>
      </footer>
    </Dialog>}
  </div>
}
