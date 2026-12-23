import { useContext, useLayoutEffect, useRef, useState } from 'react'
import { ArrowUp, ArrowUpRight, BookOpen, BookPlus, Check, ChevronDown, Copy, FileText, Paperclip, Pin, Quote, SquarePen, X } from 'lucide-react'
import type { Repository } from '../data/repositories'
import { sampleOf } from '../data/sessionSamples'
import type { Conversation, ConversationStore } from '../session/model'
import type { Draft } from '../session/origins'
import type { Monitor } from '../dispatch/model'
import { labels } from '../dispatch/model'
import { today, type Memory } from '../knowledge/model'
import type { Entry } from '../knowledge/entries'
import { usePreference, hasPendingConflict, revealConflict } from '../shared/preferences'
import { SettingsContext } from '../shared/settings'
import { copyText, menuFor } from '../shared/context'
import { IconButton, Menu } from '../shared/ui'
import type { PanelId } from './layoutModel'
import { OutlinePanel } from './OutlinePanel'
import './writingPanels.css'

type Props={id:PanelId;monitor:Monitor;store:ConversationStore;repo:Repository;memory:Memory}
type Reference=(title:string,body:string)=>void

export function WritingPanel(props:Props) {
  const {id,monitor,store,repo}=props
  const sessions=store.list.filter(s=>s.projectId===repo.id)
  const [selected,select]=usePreference('desk.session.'+repo.id,'')
  const owner=sessions.find(s=>s.id===selected)??sessions[0]
  function create() {
    const id=store.create(repo.project)
    if (id) select(id)
  }
  if(!owner)return <button className="wp-link" onClick={create}><SquarePen size={15}/>新建项目会话</button>
  if(!['chat','notes','knowledge','outline'].includes(id))return null
  return <WritingView {...props} sessions={sessions} owner={owner} select={select} create={create}/>
}

function WritingView({id,repo,monitor,memory,store,sessions,owner,select,create}: Props & {
  sessions:Conversation[];owner:Conversation;select:(id:string)=>void;create:()=>void
}) {
  const [draft,change]=usePreference<Draft>('draft.'+owner.id,{text:'',reference:''})
  const cite:Reference=(title,body)=>{
    change(old=>({...old,reference:title,referenceText:body,source:undefined,referenceOrigin:undefined,citedAttachmentId:undefined}))
    const field=document.querySelector<HTMLTextAreaElement>('.wp-chat textarea')
    if(field&&field.offsetWidth>0)field.focus()
    else monitor.openSession(owner.id)
  }
  if(id==='outline')return <OutlinePanel repo={repo} onReference={cite}/>
  if(id==='knowledge')return <Reading repo={repo} memory={memory} monitor={monitor} cite={cite}/>
  if(id==='notes')return <Notes repo={repo} memory={memory} monitor={monitor} cite={cite}/>
  return <Chat owner={owner} store={store} monitor={monitor} draft={draft} change={change}
    sessions={sessions} select={select} create={create}/>
}

function Chat({owner,store,monitor,draft,change,sessions,select,create}:{
  owner:Conversation;store:ConversationStore;monitor:Monitor;draft:Draft;change:(draft:Draft)=>void
  sessions:Conversation[];select:(id:string)=>void;create:()=>void
}) {
  const {ctrlSend}=useContext(SettingsContext)
  const [uploads]=usePreference<unknown[]>('attachments.'+owner.id,[])
  const [error,warn]=useState('')
  const feed=useRef<HTMLDivElement>(null)
  const input=useRef<HTMLTextAreaElement>(null)
  const turns=store.inbox[owner.id]??[]
  const records=new Map(store.records.map(r=>[r.id,r]))
  const last=records.get(owner.runIds.at(-1)??'')
  const seed=owner.runIds.map(id=>records.get(id)).filter(r=>r&&r.submittedAt==null).at(-1)
  const sample=seed&&sampleOf(seed)
  const show=()=>monitor.openSession(owner.id)
  const full=!!(uploads.length||draft.citedAttachmentId||draft.parentId||draft.revise||draft.referenceOrigin)
  useLayoutEffect(()=>{
    if(feed.current)feed.current.scrollTop=feed.current.scrollHeight
    warn('')
  },[turns.length,owner.id])
  function send() {
    if(hasPendingConflict('draft.'+owner.id))return revealConflict('draft.'+owner.id)
    if(full)return show()
    if(!draft.text.trim())return
    try {
      store.addTurn(owner.id,{body:draft.text.trim(),reference:draft.reference,referenceText:draft.referenceText,
        source:draft.source??last?.id})
      change({text:'',reference:''})
      input.current?.focus()
    }catch(e) {warn(e instanceof Error?e.message:'未能发送，草稿已保留。')}
  }
  function actions(text:string) {
    return (event:React.MouseEvent)=>menuFor(event,[
      {label:'复制消息',icon:Copy,action:()=>copyText(text)},
      {label:'放入输入框',icon:SquarePen,action:()=>{
        change({...draft,text:[draft.text,text].filter(Boolean).join('\n')})
        input.current?.focus()
      }},
      {label:'打开完整会话',icon:ArrowUpRight,action:show},
    ])
  }
  return <div className="wp-panel wp-chat">
    <div className="wp-bar" onContextMenu={e=>menuFor(e,[
      {label:'打开完整会话',icon:ArrowUpRight,action:show},
      {label:'新建会话',icon:SquarePen,action:create},
      {label:'复制会话名',icon:Copy,action:()=>copyText(owner.title)},
    ])}>
      <Menu label="工作区会话" align="left" className="wp-link" choices={sessions.map(s=>({
        key:s.id,label:s.title,selected:s.id===owner.id,action:()=>select(s.id),
      }))}><span className="truncate">{owner.title}</span><ChevronDown size={13}/></Menu>
      <span className="spacer"/>
      <IconButton icon={SquarePen} size={15} label="在工作区新建会话" onClick={create}/>
      <IconButton icon={ArrowUpRight} size={16} label="打开完整会话" onClick={show}/>
    </div>
    <div className="wp-stream" role="log" aria-label="工作区最近消息" ref={feed}>
      {sample&&turns.length<3&&<>
        <p className="wp-question" onContextMenu={actions(sample.request)}>{sample.request}</p>
        <p onContextMenu={actions(sample.reply)}>{sample.reply}</p>
      </>}
      {!turns.length&&!sample&&<p className="wp-muted">描述想完成的工作，或从其他面板引用内容。</p>}
      {turns.slice(-4).map(t=>{
        const run=t.runId&&records.get(t.runId)
        const reply=t.answer??(run?(run.error??run.workers[0].action):'已记录需求提议，可在完整会话调整。')
        return <div key={t.id}>
          <p className="wp-question" onContextMenu={actions(t.body)}>
            {t.reference&&<small className="truncate">{t.reference}</small>}{t.body}
          </p>
          <p onContextMenu={actions(reply)}>{run&&<button title="查看本次运行" onClick={()=>monitor.discuss(run)}>{labels[run.status]}<ArrowUpRight size={13}/></button>}{reply}</p>
        </div>
      })}
    </div>
    {error&&<p role="alert">{error}</p>}
    {draft.reference&&<div className="wp-citation"><Quote size={13}/><span className="truncate" title={draft.referenceText}>{draft.reference}</span>
      <IconButton icon={X} size={13} label="移除工作区引用" onClick={()=>change({...draft,reference:'',referenceText:undefined,source:undefined,referenceOrigin:undefined,citedAttachmentId:undefined})}/>
    </div>}
    {full&&<button className="wp-link" onClick={show}><Paperclip size={14}/>关联内容已保留，在完整会话发送</button>}
    <div className="wp-composer">
      <textarea rows={1} ref={input} value={draft.text} aria-label="工作区会话输入框"
        placeholder="与 Agent 对话…" onChange={e=>change({...draft,text:e.target.value})}
        onKeyDown={e=>{
          if(e.key==='Enter'&&!e.nativeEvent.isComposing&&e.keyCode!==229&&!e.shiftKey&&(!ctrlSend||e.ctrlKey||e.metaKey)){
            e.preventDefault();send()
          }
        }}/>
      <IconButton label={full?'在会话中继续':'发送工作区消息'} icon={full?ArrowUpRight:ArrowUp} size={16} disabled={!full&&!draft.text.trim()} onClick={send}/>
    </div>
  </div>
}

type Context={memory:Memory;repo:Repository;monitor:Monitor;cite:Reference}

function Notes({repo,memory,monitor,cite}:Context) {
  const [text,write]=usePreference('desk.notes.'+repo.id,'')
  const [noteId,link]=usePreference('desk.note-entry.'+repo.id,'')
  const existing=memory.entries.find(e=>e.id===noteId&&e.scope===repo.project&&!e.archived)
  const body=text.trim()
  const recorded=existing&&existing.body===body
  const title=body.split('\n')[0].slice(0,38)
  function save() {
    const id=existing?.id??'desk-'+crypto.randomUUID()
    memory.save({id,title,body,kind:'项目知识',scope:repo.project,date:today(),pinned:existing?.pinned??false,
      archived:false,tags:existing?.tags??['随手记']})
    link(id)
  }
  const reference=()=>cite('随手记 / '+title,body)
  return <div className="wp-panel wp-notes">
    <textarea value={text} aria-label="项目随手记" placeholder={repo.id==='harbor'?'记下下一章的转折、对白或待回收的线索…':'写下想法或待核对的细节…'}
      onChange={e=>write(e.target.value)}/>
    <div className="wp-bar" onContextMenu={e=>menuFor(e,[
      {label:'复制随手记',icon:Copy,disabled:!body,action:()=>copyText(body)},
      {label:'引用到会话',icon:Quote,disabled:!body,action:reference},
      {label:'存入知识库',icon:BookPlus,disabled:!body||!!recorded,action:save},
    ])}>
      <small className="wp-muted">{Array.from(body).length} 字</small>
      <span className="spacer"/>
      {recorded?<button className="wp-link" onClick={()=>monitor.openTool('knowledge',noteId)}><Check size={14}/>已存入知识库</button>:
        <button className="wp-link" disabled={!body} onClick={save}><BookPlus size={14}/>{existing?'更新知识':'存入知识库'}</button>}
      <button className="wp-link" disabled={!body} onClick={reference}><Quote size={14}/>引用</button>
    </div>
  </div>
}

function Reading({repo,memory,monitor,cite}:Context) {
  const [global,toggle]=useState(false)
  const entries=memory.entries.filter(e=>!e.archived&&e.scope===(global?'全局':repo.project))
    .sort((a,b)=>Number(b.pinned)-Number(a.pinned))
  const open=(entry:Entry)=>monitor.openTool('knowledge',entry.id)
  return <div className="wp-panel">
    <div className="wp-bar">
      <div className="switcher">{['本项目','全局'].map((label,i)=><button key={label} aria-pressed={global===!!i} onClick={()=>toggle(!!i)}>{label}</button>)}</div>
      <span className="spacer"/>
      <button className="wp-link" onClick={()=>monitor.openTool('knowledge')}>知识库<ArrowUpRight size={13}/></button>
    </div>
    <div className="wp-stream">
      {entries.map(e=>{
        const reference=()=>cite('知识库 / '+e.title,e.body)
        return <div className="wp-entry" key={e.id} onContextMenu={event=>menuFor(event,[
          {label:'打开知识',icon:BookOpen,action:()=>open(e)},
          {label:'引用到会话',icon:Quote,action:reference},
          {label:e.pinned?'取消置顶':'置顶',icon:Pin,action:()=>memory.save({...e,pinned:!e.pinned})},
          {label:'复制正文',icon:Copy,action:()=>copyText(e.body)},
        ])}>
          <button onClick={()=>open(e)} title={e.title}><FileText size={16}/><span>
            <b className="truncate">{e.title}</b><small className="truncate">{e.body.replace(/\s+/g,' ')}</small>
          </span></button>
          <IconButton icon={Quote} label={'引用 '+e.title} size={15} onClick={reference}/>
        </div>
      })}
      {!entries.length&&<p className="wp-muted">暂无项目知识。可将随手记存入此处。</p>}
    </div>
  </div>
}
