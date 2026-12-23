import { replyOf } from './threadEntries'
import { useState, useRef, useLayoutEffect } from 'react'
import { ChevronDown, ChevronRight, Network, PanelRightOpen, Files, GitPullRequest, Download } from 'lucide-react'
import { IconButton, Menu } from '../shared/ui'
import { menuFor, copyText } from '../shared/context'
import { downloadFile, fileSize } from '../files/files'
import { instanceState, type Run } from '../data/runs'
import type { FileItem } from '../files/files'
import { FileList } from '../files/FileList'
import { sampleOf } from '../data/sessionSamples'
import { Glyph } from '../shared/Glyph'
import { StatusMark } from '../topology/Graph'
import { labels } from '../dispatch/model'
import { TaskRecord } from './TaskRecord'
import { observing } from './runtime'
import type { ConversationStore,Turn } from './model'

type Props={
  run:Run; store:ConversationStore
  track:(run:Run,workerId?:string)=>void; show:()=>void; visible:boolean
  openFile:(file:FileItem)=>void; follow:(id:string)=>void; followProposal:(id:string)=>void
  source?:Turn
  onMessageMenu:(e:React.MouseEvent,text:string)=>void
}
export function Exchange({ run,track,show,visible,openFile,store,follow,followProposal,source,onMessageMenu }:Props) {
  const sample = sampleOf(run)
  const [expanded, setExpanded] = useState(false)
  const [allFiles,setFiles]=useState(false)
  const [narrowOpen,expand]=useState(false)
  const group=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if(allFiles || narrowOpen) group.current?.scrollIntoView({block:'nearest'})
  },[allFiles,narrowOpen])
  const doc = sample.paragraphs.length > 0
  const active=observing(run)
  const ahead=store.records.find(r=>r.id===run.queuedBehind)
  const reply=replyOf(run)
  const attachments=store.filesFor(run.id)
  const agent=attachments.filter(f=>f.resource==='brief')
  const delivery=attachments.find(f=>f.resource==='delivery-files')
  const reports=attachments.filter(f=>f.origin==='worker')
  const previous=run.revisionOf?store.records.find(r=>r.id===run.revisionOf):undefined
  const changes=store.revisions.get(run.id)??[]
  const next=changes[0]
  const jump=(entry:typeof next)=>entry.run?follow(entry.run.id):followProposal(entry.turnId!)
  function actions(e:React.MouseEvent) {
    menuFor(e,[
      {label:active?'查看执行记录':'打开交付物',icon:PanelRightOpen,action:show},
      {label:'查看运行拓扑',icon:Network,action:()=>track(run)},
      {label:expanded?'收起派工记录':'展开派工记录',icon:ChevronDown,action:()=>setExpanded(!expanded)},
      {label:'复制下发原文',icon:Files,action:()=>void copyText(run.workers[0].instruction)},
      ...(delivery?[{label:'下载交付文件',icon:Download,action:()=>void downloadFile(delivery)}]:[]),
    ])
  }
  return <>
    {!source && <p className="user-says" data-message={run.id} data-entry-key={'user/'+run.id} onContextMenu={e=>onMessageMenu(e,sample.request)}>{sample.request}</p>}
    {sample.clarification && <>
      <p data-entry-key={'question/'+run.id} onContextMenu={e=>onMessageMenu(e,sample.clarification!.question)}>{sample.clarification.question}</p>
      <p className="user-says" data-entry-key={'clarify/'+run.id} onContextMenu={e=>onMessageMenu(e,sample.clarification!.answer)}>{sample.clarification.answer}</p>
    </>}
    <div className="dispatch-event">
      <div className="dispatch-state" onContextMenu={actions}>
        <button className="run-summary" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          <StatusMark state={instanceState(run,run.workers[0])}/>
          <span className="flow-label truncate">{run.workflow}</span>
          {run.workflowVersion&&<small>v{run.workflowVersion}</small>}
          <span>{run.phase==='checking'&&run.status==='running'?'机器检查中':store.accepted.includes(run.id)?'已验收':labels[run.status]}</span>
          <ChevronDown size={14}/>
        </button>
        <span className="spacer"/>
        <button className="locate" onClick={() => track(run)}><Network size={15}/>查看拓扑</button>
      </div>
      {expanded && <TaskRecord run={run} store={store}/>}
    </div>
    <p className="agent-reply" data-entry-key={'reply/'+run.id} onContextMenu={e=>onMessageMenu(e,reply)}>{reply}</p>
    {active && <div className="execution-links">
      {!visible&&<button className="plan-action" onClick={show}><PanelRightOpen size={14}/>查看执行记录</button>}
      {ahead&&run.status==='queued'&&<button className="plan-action" onClick={()=>track(ahead)}>查看正在执行的任务<ChevronRight size={13}/></button>}
      {run.retriedBy&&<button className="plan-action" onClick={()=>follow(run.retriedBy!)}>查看重试<ChevronRight size={13}/></button>}
    </div>}
    {run.retryOf&&<button className="revision-jump" onClick={()=>follow(run.retryOf!)}>
      <GitPullRequest size={14}/>从原需求重试<ChevronRight size={14}/>
    </button>}
    {previous && !run.retryOf && <button className="revision-jump" onClick={()=>follow(previous.id)}>
      <GitPullRequest size={14}/>上次交付<span className="truncate">{previous.title}</span><ChevronRight size={14}/>
    </button>}
    {changes.length>1?<Menu className="revision-jump" label={'查看后续修改 '+run.title} align="left"
      filterLabel="搜索后续修改" choices={changes.map((entry,i)=>({
        key:entry.key,label:(i+1)+' · '+(entry.run?labels[entry.run.status]:'待确认')+' · '+entry.title,action:()=>jump(entry)
      }))}>
      <GitPullRequest size={14}/>后续修改 {changes.length} 条<ChevronDown size={14}/>
    </Menu>:next && <button className="revision-jump" onClick={()=>jump(next)}>
      <GitPullRequest size={14}/>{next.run?'后续修改':'待确认提议'}<span className="truncate">{next.title}</span><ChevronRight size={14}/>
    </button>}
    <div className="assistant-attachments" ref={group} data-open={narrowOpen}>
      <button className="narrow-files report-toggle" aria-expanded={narrowOpen} onClick={()=>expand(!narrowOpen)}>
        <Files size={15}/>相关文件 {agent.length+reports.length}<ChevronDown size={13}/>
      </button>
      <FileList files={agent} open={openFile}/>
      {reports.length>0&&<button className="report-toggle" aria-expanded={allFiles} onClick={()=>setFiles(!allFiles)}>
        <Files size={15}/>Worker 文件 {reports.length}<ChevronDown size={13}/>
      </button>}
      {(allFiles||narrowOpen)&&<FileList files={reports} open={openFile}/>}
    </div>
    {!active && <div className={delivery?'submitted-files':'artifact-entry'}>
      <button className="artifact-link" onClick={show} aria-pressed={visible} onContextMenu={actions}>
      <Glyph glyph={doc ? 'document' : 'browser'}/>
      <span className="file-copy">
        <b className="truncate">{sample.artifactTitle}</b>
        <small>{delivery ? '最终交付 · Markdown · '+fileSize(delivery.size) : doc ? '文档' : '交互预览'}{visible ? ' · 已打开' : ''}</small>
      </span>
      <PanelRightOpen size={16}/>
      </button>
      {delivery && <IconButton label={'下载 '+delivery.name} icon={Download} size={15} onClick={()=>void downloadFile(delivery)}/>}
    </div>}
  </>
}

