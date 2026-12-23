import {ElementCitation} from '../browser/ElementCitation'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import {
  ArrowUp, ChevronDown, ChevronRight, Copy, Files, FileText, FolderClosed, History, ListPlus,
  MessageSquare, Network, PanelRightOpen, Quote, Search, Workflow, X,
} from 'lucide-react'
import { IconButton, Menu } from '../../shared/ui'
import { copyText, menuFor } from '../../shared/context'
import { Glyph } from '../../shared/Glyph'
import { followReadingPoint } from '../../files/fileAnchors'
import type { ChatProps,HostRun } from '../types'
import { statusName } from '../graph/projection'
import { errorText } from '../api'
import { AttachmentPicker,MessageFiles,UploadList } from './attachments'
import { addFiles, rowsFromServer } from './attachmentProtocol'
import { useLiveChat } from './useLiveChat'
import { TaskPanel } from './TaskPanel'
import { Thinking } from './Thinking'
import { AgentResponse } from './AgentResponse'
import { MessageText } from './MessageText'
import { Submission } from './Brief'
import { ReferenceRun } from '../records/ProjectLinks'
import '../../session/session.css'
import '../../session/tasks.css'
import '../../session/attachments.css'
import './liveChat.css'

function RunLink({id,run,title,state,open}:{id:string;run?:HostRun;title:string;state?:string;open:ChatProps['openRun']}) {
  const code=run?.status??state
  return <div className="dispatch-state host-run-link" data-run-id={id} onContextMenu={e=>menuFor(e,[
    {label:'查看拓扑',icon:Network,action:()=>open(id,'graph')},
    {label:'查看交付证据',icon:FileText,action:()=>open(id,'delivery')},
    {label:'复制运行编号',icon:Copy,action:()=>copyText(id)},
  ])}>
    <button className="run-summary" title={title} onClick={()=>open(id,'graph')}>
      <Network size={15}/><b className="truncate">{title}</b>
      <span>{code?statusName(code):'已提交'}</span>
    </button>
    <span className="spacer"/>
    <button className="locate" onClick={()=>open(id,'graph')}>查看拓扑</button>
    <button className="locate" onClick={()=>open(id,'delivery')}>交付证据</button>
  </div>
}

export function LiveChat(host:ChatProps) {
  const {project,session,openRun,openFile,active,focusMessageId}=host
  const chat=useLiveChat(host)
  const {draft,edit,history,disabled,runs}=chat
  const input=useRef<HTMLTextAreaElement>(null)
  const panel=useRef<HTMLDivElement>(null)
  const [drag,setDrag]=useState(false)
  const [searching,show]=useState(false)
  const [query,find]=useState('')
  const [position,choose]=useState(0)
  const lastFocus=useRef<string|undefined>(undefined)
  const stamp=useRef<string|undefined>(undefined)
  const search=useRef<HTMLInputElement>(null)
  const read=useRef<number|null>(null)
  const pinned=useRef(true)
  const matches=query.trim()?(history??[]).filter(item=>
    [item.text,...item.attachments.map(file=>file.name)].join(' ').toLowerCase().includes(query.trim().toLowerCase())):[]
  const hit=matches[position%matches.length]
  const documents=history?.flatMap((message,index)=>rowsFromServer(session.id,message.attachments)
    .map(row=>({row,index}))).reverse()??[]
  const citation=host.citation
  const byMessage=new Map<string,HostRun[]>()
  for(const run of runs)if(run.sourceMessageId) {
    const rows=byMessage.get(run.sourceMessageId)??[]
    rows.push(run)
    byMessage.set(run.sourceMessageId,rows)
  }
  useLayoutEffect(()=>{
    if(!active||!chat.composer.ready||!citation||stamp.current===citation.token)return
    stamp.current=citation.token
    const {runId,text,token,parentWork,element}=citation
    edit(old=>({...old,citation:{runId,text,token,parentWork,element}}))
    host.consumeCitation()
    input.current?.focus({preventScroll:true})
  },[active,citation?.token,chat.composer.ready])
  useLayoutEffect(()=>{
    const list=panel.current
    if(!list||!active)return
    if(read.current!=null&&!pinned.current)list.scrollTop=read.current
    const track=()=>{
      if(!list.clientHeight)return
      read.current=list.scrollTop
      pinned.current=list.scrollHeight-list.clientHeight-list.scrollTop<24
    }
    let release:(()=>void)|undefined
    const keepLink=(event:MouseEvent)=>{
      const link=event.target instanceof Element&&event.target.closest('.message-path')
      if(!link||!list.clientHeight)return
      release?.()
      pinned.current=false
      const top=()=>link.getBoundingClientRect().top-list.getBoundingClientRect().top
      const fraction=top()/list.clientHeight
      release=followReadingPoint(list,()=>{
        if(link.isConnected)list.scrollTop+=top()-fraction*list.clientHeight
      })
    }
    list.addEventListener('scroll',track,{passive:true})
    list.addEventListener('click',keepLink,true)
    list.addEventListener('contextmenu',keepLink,true)
    return ()=>{
      release?.()
      list.removeEventListener('scroll',track)
      list.removeEventListener('click',keepLink,true)
      list.removeEventListener('contextmenu',keepLink,true)
    }
  },[active])
  useLayoutEffect(()=>{
    const list=panel.current
    if(!active||!list||!history)return
    if(focusMessageId&&lastFocus.current!==focusMessageId) {
      const target=list.querySelector<HTMLElement>('[data-message-id="'+CSS.escape(focusMessageId)+'"]')
      if(target) {
        lastFocus.current=focusMessageId
        target.scrollIntoView({block:'center'})
        pinned.current=false
        return
      }
    }
    if(hit)return
    if(pinned.current)list.scrollTop=list.scrollHeight
  },[history,active,focusMessageId,chat.pending,chat.tasks,hit])
  useLayoutEffect(()=>{
    if(!hit||!active)return
    panel.current?.querySelector('[data-current="true"]')?.scrollIntoView({block:'center'})
  },[active,hit?.id])
  useLayoutEffect(()=>{
    if(active&&!chat.reading&&history&&!history.length&&!chat.failure&&
      !document.querySelector('dialog[open],[role=menu]'))input.current?.focus({preventScroll:true})
  },[session.id,active,chat.reading])
  useEffect(()=>{
    if(!active)return
    const keys=(event:KeyboardEvent)=>{
      if(event.defaultPrevented||event.isComposing||document.querySelector('dialog[open],[role=menu]'))return
      if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='f'&&panel.current?.closest('.primary-pane')?.contains(event.target as Node)) {
        event.preventDefault();show(true);search.current?.focus()
      }
    }
    window.addEventListener('keydown',keys)
    return ()=>window.removeEventListener('keydown',keys)
  },[active])
  function setFiles(files:File[]){edit(old=>({...old,files}))}
  function add(incoming:FileList) {
    if(chat.pending||chat.readOnly)return
    try {setFiles(addFiles(draft.files,Array.from(incoming)));chat.warn('')}
    catch(error) {chat.warn(errorText(error))}
  }
  function insert(text:string) {
    edit(old=>({...old,text:[old.text,text].filter(Boolean).join('\n')}))
    input.current?.focus({preventScroll:true})
  }
  function send() {pinned.current=true;chat.send()}
  function step(by:number){if(matches.length)choose((position+by+matches.length)%matches.length)}
  function closeSearch(){show(false);find('');choose(0)}
  const empty=history&&!history.length&&!chat.failure&&!chat.reading
  const baseError=chat.baseError(chat.base)
  const enabledFlows=host.workflows.filter(w=>w.enabled)
  const textLocked=!!chat.pending||chat.readOnly||!chat.composer.ready
  return <div className="host-chat">
    <div className="session-head">
      <button className="project-link" onClick={host.openProject} aria-label={'打开项目 '+project.name} title={project.name}>
        <FolderClosed size={16}/><span className="project-crumb">{project.name}</span>
      </button>
      <ChevronRight size={14} className="project-crumb"/>
      <h1 className="truncate" title={session.title}>{session.title}</h1>
      <div className="spacer"/>
      {runs.length>0&&<Menu label="会话中的运行记录" filterLabel="查找运行或编号" className="session-jump" choices={runs.map(run=>({
        key:run.id,label:run.title+' · '+statusName(run.status),search:run.id,action:()=>openRun(run.id,'graph'),
      }))}><History size={16}/><span>{runs.length} 次运行</span></Menu>}
      <IconButton icon={Search} label="搜索本会话" size={16} aria-pressed={searching} onClick={()=>searching?closeSearch():show(true)}/>
      {!!documents.length&&<Menu label="会话文件" filterLabel="搜索会话文件" className="icon-button"
        choices={documents.map(({row,index})=>({
          key:row.id,label:row.name+' · 消息 '+(index+1),disabled:!row.url&&row.text==null,
          action:()=>openFile({id:row.id,title:row.name,url:row.url,
            blob:row.text==null?undefined:new Blob([row.text],{type:'text/plain;charset=utf-8'})}),
        }))}><Files size={16}/></Menu>}
      {!host.workspaceOpen&&<IconButton icon={PanelRightOpen} label="展开项目工作区" onClick={host.toggleWorkspace}/>}
    </div>
    <div className="session-column" onDragOver={e=>{if(e.dataTransfer.types.includes('Files')){
      e.preventDefault();setDrag(true)
    }}} onDragLeave={e=>{if(!e.currentTarget.contains(e.relatedTarget as Node|null))setDrag(false)}}
      onDrop={e=>{e.preventDefault();setDrag(false);if(e.dataTransfer.files.length)add(e.dataTransfer.files)}}>
      {drag&&<div className="drop-message">松开以添加到当前会话</div>}
      {searching&&<div className="host-find" data-no-context>
        <Search size={14}/><input ref={search} autoFocus type="search" aria-label="搜索会话内容" value={query} placeholder="消息或附件"
          onChange={e=>{find(e.target.value);choose(0)}}
          onKeyDown={e=>{if(e.nativeEvent.isComposing)return
            if(e.key==='Enter'){e.preventDefault();step(e.shiftKey?-1:1)}
            if(e.key==='Escape'){e.preventDefault();e.stopPropagation();closeSearch()}
          }}/>
        <small>{matches.length?(position%matches.length+1)+' / '+matches.length:query?'无结果':''}</small>
        <IconButton icon={ChevronDown} label="下一条匹配" size={14} onClick={()=>step(1)} disabled={matches.length<2}/>
        <IconButton icon={X} label="关闭会话搜索" size={14} onClick={closeSearch}/>
      </div>}
      <div className="thread-stage"><div className="thread" ref={panel} role="log" aria-label="会话消息">
        {chat.reading&&!history&&<p className="submitted" role="status">正在读取会话…</p>}
        {chat.failure&&<p role="alert" className="attachment-error">{chat.failure}<button className="plan-action" onClick={chat.retryRead}>重试读取</button></p>}
        {empty&&<div className="new-thread"><Glyph glyph="orchestrator"/>
          <h2>想在「{project.name}」里做什么？</h2>
          <p>{chat.composer.agent?'可以先问项目问题，或直接告诉我需要做什么。':'直接说需求，也可以拖入参考文件。'}</p>
        </div>}
        {history?.map(item=>{
          const state=chat.tasks[item.id]
          const user=item.role==='user'
          const linked=byMessage.get(item.id)??[]
          const preparing=!!(state?.generating||(!state&&!linked.length&&item.preparing))
          const thought=state?.work?.reasoning??state?.reasoning??(!state?item.reasoning:undefined)
          const plan=state?.work?.sessionPlan
          const origin=item.agentBase??state?.receipt?.id??(linked.length===1?linked[0].id:undefined)
          return <ReferenceRun.Provider key={item.id} value={origin}>
          <div className="turn" data-message-id={item.id} data-current={hit===item||undefined}>
            <div className={user?'user-says':'host-answer'} onContextMenu={e=>{
              const selected=window.getSelection()
              const text=selected?.anchorNode&&e.currentTarget.contains(selected.anchorNode)&&selected.toString()||item.text
              menuFor(e,[
                {label:'复制消息',icon:Copy,action:()=>copyText(text),disabled:!text},
                {label:'引用消息',icon:MessageSquare,action:()=>insert('引用「'+text+'」'),disabled:textLocked||!text},
                ...!state&&!item.preparing&&!linked.length&&item===chat.lastUser?
                  [{label:'从最新消息整理提议',icon:ListPlus,action:()=>chat.regenerate(item.id),disabled}]:[],
              ])
            }}>
              {!user&&<small>{item.role==='assistant'?'Agent':'系统'}</small>}
              {!user&&<Thinking text={thought} onRead={()=>{pinned.current=false}}/>}
              {!user&&<AgentResponse activity={item.activity}/>}
              {item.text&&<MessageText text={item.text}/>}
              <MessageFiles sid={session.id} files={item.attachments} openFile={openFile}/>
            </div>
            {user&&<Thinking text={thought} pending={preparing} onRead={()=>{pinned.current=false}}/>}
            {user&&<AgentResponse plan={plan} activity={plan?.activity??item.activity}/>}
            {state?.receipt&&state.card&&<Submission card={state.card} base={chat.baseLabel(state.base)}
              workflow={host.workflows.find(w=>w.id===state.card?.workflowId)?.name??state.card.workflowId}
              onRead={()=>{pinned.current=false}}/>}
            {!state&&!linked.length&&item.workError&&<p className="attachment-error" role="alert">{item.workError}</p>}
            {state&&!linked.length&&!state.receipt&&<TaskPanel id={item.id} chat={chat} host={host} state={state}/>}
            {state?.receipt&&!linked.some(run=>run.id===state.receipt?.id)&&<RunLink id={state.receipt.id}
              title={state.card!.title} open={openRun} state={state.receipt.status}/>}
            {linked.map(run=><RunLink key={run.id} id={run.id} title={run.title} open={openRun} run={run}/>)}
            {!item.agent&&!state&&!item.preparing&&!linked.length&&item===chat.lastUser&&!chat.pending&&!chat.readOnly&&
              <button className="recorded" disabled={disabled} onClick={()=>chat.regenerate(item.id)}>
                <ListPlus size={14}/>从最新消息整理提议<ChevronRight size={13}/>
              </button>}
          </div></ReferenceRun.Provider>
        })}
      </div></div>
      <div className="compose-footer">
        {chat.readOnly&&<p role="status" className="host-task-note">已归档 · 仅查看</p>}
        {chat.changed&&<p className="host-task-note">正在核对会话工作流…</p>}
        {(!chat.workflow||(baseError&&(!chat.composer.agent||project.sourceBound||chat.base.baseRunId))||chat.versions.error)&&<p role="status" className="host-task-note">
          {!chat.workflow?(chat.composer.agent?'可以继续讨论，执行前请选择可用工作流。 ':'绑定的工作流未启用，请选择可用工作流。 '):''}
          {baseError||chat.versions.error}
          {chat.versions.error&&<button className="plan-action" onClick={chat.versions.refresh}>重新读取起点</button>}
        </p>}
        <div className="session-meta">
          {enabledFlows.length?<Menu label="会话工作流" className="session-branch" align="left" filterLabel="搜索已启用工作流"
            choices={enabledFlows.map(flow=>({key:flow.id,label:flow.name,search:flow.id,selected:chat.workflowId===flow.id,
              disabled:textLocked,action:()=>void chat.changeBinding(flow.id)}))}>
            <Workflow size={14}/><span className="truncate">{chat.workflow?.name??'选择工作流'}</span><ChevronDown size={13}/>
          </Menu>:<span>暂无可用工作流</span>}
          <Menu label="选择起始版本" className="session-branch" align="left" filterLabel="查找已验收版本"
            choices={chat.baseChoices(chat.base,origin=>{if(!textLocked)chat.setBase(origin)})}>
            <FolderClosed size={14}/><span className="truncate">{chat.baseLabel(chat.base)}</span><ChevronDown size={13}/>
          </Menu>
        </div>
        <div className="compose-box">
          {chat.pending&&!Object.values(chat.tasks).some(t=>t.generating)&&<p className="host-task-note" role="status">{chat.pending}…</p>}
          {chat.warning&&<p className="attachment-error" role="alert">{chat.warning}</p>}
          {chat.composer.error&&<div role="alert" className="attachment-error">{chat.composer.error}
            {chat.composer.conflict?<button className="plan-action" onClick={chat.composer.restoreServer}>采用服务端草稿</button>:
              <button className="plan-action" onClick={chat.composer.retry}>重试草稿同步</button>}
          </div>}
          {chat.unconfirmed&&<div className="host-task-note">
            消息保存结果未确认，请先核对会话，避免重复发送。
            <div><button className="plan-action" onClick={chat.retryRead}>核对会话</button>
            <button className="plan-action" disabled={disabled} onClick={()=>chat.acknowledge(false)}>已保存，清除草稿</button>
            <button className="plan-action" disabled={disabled} onClick={()=>chat.acknowledge(true)}>保留草稿</button></div>
          </div>}
          <UploadList files={draft.files} disabled={textLocked} change={setFiles} openFile={openFile}/>
          {draft.citation?.element?<ElementCitation element={draft.citation.element} disabled={textLocked}
            remove={()=>edit(old=>({...old,citation:undefined}))}/>:draft.citation&&<div className="ref-line">
            <Quote size={13}/><span className="truncate" title={draft.citation.text}>{draft.citation.parentWork?
              '上级需求 '+draft.citation.parentWork.workerId+' · '+draft.citation.text:draft.citation.runId?
              '反馈「'+(project.runs.find(r=>r.id===draft.citation?.runId)?.title??draft.citation.runId)+'」':'文件引用'} {draft.citation.text}</span>
            <IconButton label="取消引用" icon={X} size={14} disabled={textLocked} onClick={()=>edit(old=>({...old,citation:undefined}))}/>
          </div>}
          <textarea aria-label="会话输入框" ref={input} rows={1} value={draft.text} readOnly={textLocked}
            placeholder={draft.citation?.element?'想对这个元素做什么调整？':draft.citation?'这次交付需要怎么改？':chat.composer.agent?'询问项目，或交代要做的事…':'直接描述需求，明确后开始执行…'}
            onChange={e=>edit({...draft,text:e.target.value})}
            onPaste={e=>{if(e.clipboardData.files.length){e.preventDefault();add(e.clipboardData.files)}}}
            onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing&&e.keyCode!==229){
              e.preventDefault();send()
            }}}/>
          <div className="compose-actions">
            <AttachmentPicker files={draft.files} disabled={textLocked} change={setFiles} onError={chat.warn}/>
            <span className="spacer"/>
            <IconButton icon={ArrowUp} label={chat.composer.agent?'发送消息':'发送需求'} size={18} className="send" onClick={send}
              disabled={disabled||chat.unconfirmed||!draft.text.trim()&&!draft.files.length}/>
          </div>
        </div>
      </div>
    </div>
  </div>
}
