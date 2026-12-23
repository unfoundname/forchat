import { useEffect, useRef, useState } from 'react'
import {
  ArrowRight, CircleStop, Copy, Ellipsis, FileText, Folder, MessageSquarePlus, MessagesSquare,
  Pause, Play, RotateCcw, ScanEye, Send, type LucideIcon,
} from 'lucide-react'
import type { Run } from '../data/runs'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { copyText } from '../shared/context'
import type { Monitor } from './model'

interface Choice { label:string; icon:LucideIcon; action:()=>void }

export function runCommands(item:Run, monitor:Monitor, ask:(id:string)=>void) {
  const {store,select}=monitor
  const commands:Choice[]=[]
  if(item.submittedAt==null) {
    if(item.status==='running')commands.push({label:'继续预演',icon:Play,action:()=>{
      const next=store.continueExample(item)
      if(next)select(next)
    }})
    return commands
  }
  const send=(name:'pause'|'resume'|'stop')=>()=>{
    if (store.control(item,name) && item.id!==monitor.run.id) select(item)
  }
  if(item.status==='running') {
    commands.push({label:'暂停运行',icon:Pause,action:send('pause')})
  } else if(item.status==='paused') {
    commands.push({label:'恢复运行',icon:Play,action:send('resume')})
  }
  if(item.status==='running'||item.status==='paused') {
    commands.push({label:'追加指令',icon:MessageSquarePlus,action:()=>ask(item.id)})
  }
  if(item.status==='queued' && item.queuedBehind) {
    const ahead=monitor.scoped.find(run=>run.id===item.queuedBehind)
    if(ahead)commands.push({label:'查看前序运行',icon:ArrowRight,action:()=>select(ahead)})
  }
  if(item.status==='paused'||item.status==='running'||item.status==='queued') {
    commands.push({label:item.status==='queued'?'取消排队':'停止运行',icon:CircleStop,action:send('stop')})
  }
  if(item.status==='failed'||item.status==='stopped') {
    const retried=store.records.find(r=>r.id===item.retriedBy)
    commands.push(retried ? {label:'查看返修运行',icon:ArrowRight,action:()=>select(retried)} :
      {label:'重新派发',icon:RotateCcw,action:()=>{
        const next=store.retry(item)
        if(next)select(next)
      }})
  }
  return commands
}

export function runChoices(item:Run,monitor:Monitor,commands:Choice[],focusGraph:()=>void) {
  const root = item.workers.find(w=>!w.parent)
  return [
    {label:'打开会话',icon:MessagesSquare,action:()=>monitor.discuss(item)},
    ...commands,
    {label:'聚焦拓扑',icon:ScanEye,action:()=>{monitor.select(item); focusGraph()}},
    {label:'查看下发需求',icon:FileText,action:()=>monitor.select(item,root?.id)},
    {label:'查看同项目运行',icon:Folder,action:()=>monitor.scopeTo(item.project)},
    {label:'复制任务名称',icon:Copy,action:()=>copyText(item.title),separator:true},
  ]
}

export function RunCommands({item,commands,choices}:{
  item:Run; commands:Choice[]; choices:Choice[]
}) {
  const primary=item.submittedAt!=null && item.status!=='queued' ? commands[0] : undefined
  return <div className="run-actions">
    {primary && <IconButton icon={primary.icon} size={15} label={primary.label} onClick={primary.action}/>}
    <Menu label={item.title+'选项'} className="icon-button" choices={choices}><Ellipsis size={17}/></Menu>
  </div>
}

export function Instruction({run,monitor,close}:{
  run:Run; monitor:Monitor; close:()=>void
}) {
  const [text,edit]=useState('')
  const [error,warn]=useState('')
  const input=useRef<HTMLTextAreaElement>(null)
  useEffect(()=>{input.current?.focus()},[])
  const available=run.status==='running'||run.status==='paused'
  function send() {
    if(!text.trim()||!available)return
    if(!monitor.store.control(run,'message',undefined,text.trim())) {
      warn('追加失败，请核对任务状态后重试。')
      return
    }
    close()
    monitor.select(run,run.workers.find(w=>!w.parent)?.id)
  }
  return <Dialog label="追加指令" dismiss={close} className="run-instruction">
    <p>{run.project}　{run.title}</p>
    <textarea ref={input} rows={4} aria-label="补充指令" value={text} placeholder="向本轮主控补充要求…"
      onChange={e=>{edit(e.target.value);warn('')}}
      onKeyDown={e=>{if(e.key==='Enter' && !e.nativeEvent.isComposing && (e.ctrlKey || e.metaKey))send()}}/>
    <footer>
      {!available ? <span role="status">任务已离开运行状态，可复制内容回会话继续讨论。</span> :
        error ? <span role="alert">{error}</span> : <span>保留当前运行和已完成的工作</span>}
      <button disabled={!text.trim()||!available} onClick={send}><Send size={14}/>发送指令</button>
    </footer>
  </Dialog>
}
