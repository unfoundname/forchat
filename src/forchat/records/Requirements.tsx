import {useMemo,useRef,useState} from 'react'
import {ChevronDown,ChevronRight,CornerDownRight,Copy,Files,ListTree,MessageSquare,Network,Search,X} from 'lucide-react'
import {IconButton,Menu} from '../../shared/ui'
import {copyText,menuFor} from '../../shared/context'
import {segment} from '../api'
import {useRecordSync} from './useRecordSync'
import {statusName} from '../graph/projection'
import {RunTasks} from './RunTasks'
import {requirementRows} from './requirementRows'
import {Acceptance} from '../chat/Brief'
import {MessageText} from '../chat/MessageText'
import {ReferenceRun} from './ProjectLinks'
import type {RecordProps} from './ProjectRecords'
import './requirements.css'

const captions={all:'全部需求',confirmed:'已确认',proposed:'待确认'}
const limit=60
function dateLabel(timestamp?:number) {
  if(!timestamp)return ''
  const date=new Date(timestamp*1000)
  if(!Number.isFinite(date.getTime()))return ''
  return date.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})
}

export function Requirements({project,active,openRun,openSession}:RecordProps) {
  const [filter,choose]=useState<keyof typeof captions>('all')
  const [query,search]=useState('')
  const [length,increase]=useState(limit)
  const [expanded,toggle]=useState(new Set<string>())
  const [tasks,show]=useState<string>()
  const panel=useRef<HTMLDivElement>(null)
  const {value:result,error:issue,loading,retry}=useRecordSync({
    path:'/projects/'+segment(project.id)+'/requirements',active,parse:requirementRows,
    refreshKey:JSON.stringify([(project.raw.maintenance as {workRevision?:number}|undefined)?.workRevision,
      project.runs.map(r=>r.id)]),
  })

  // Do not call POST /requirements here. It starts an extraction job.
  const runs=useMemo(()=>new Map(project.runs.map(r=>[r.id,r])),[project.runs])
  const sessions=useMemo(()=>new Map(project.sessions.map(s=>[s.id,s])),[project.sessions])
  const matches=useMemo(()=>{
    const words=query.trim().toLowerCase().split(/\s+/).filter(Boolean)
    return (result?.requirements??[]).filter(row=>{
      if(filter!=='all'&&row.status!==filter)return false
      if(!words.length)return true
      const src=row.source
      const text=[row.id,row.title,row.description,row.acceptance,src?.excerpt,src?.messageId,src?.sessionId,
        src&&sessions.get(src.sessionId)?.title,...row.runIds.flatMap(id=>[id,runs.get(id)?.title])].join(' ').toLowerCase()
      return words.every(word=>text.includes(word))
    })
  },[query,filter,result,runs,sessions])
  function restart(){
    panel.current?.scrollTo({top:0})
    increase(limit)
  }
  function expand(id:string) {
    toggle(old=>{
      const next=new Set(old)
      if(next.has(id))next.delete(id)
      else next.add(id)
      return next
    })
  }
  return <>
    <div className="hr-toolbar">
      <label className="hr-filter" data-no-context>
        <Search size={15}/><input type="search" placeholder="搜索需求、原话或运行" aria-label="搜索项目需求" value={query}
          onChange={e=>{search(e.target.value);restart()}}/>
        {query&&<IconButton label="清除需求筛选" icon={X} size={13} onClick={()=>{search('');restart()}}/>}
      </label>
      <Menu label="筛选确认状态" className="hr-action" choices={(Object.keys(captions) as (keyof typeof captions)[]).map(key=>({
        key,label:captions[key],selected:filter===key,action:()=>{choose(key);restart()},
      }))}>{captions[filter]}<ChevronDown size={13}/></Menu>
    </div>
    <div className="hr-rows" ref={panel} data-scroll>
      {issue&&<p role="alert">{issue}{result?'　以下为上次读取的记录。':''}
        <button className="hr-action" disabled={loading} onClick={retry}>重新读取</button></p>}
      {loading&&!result&&<p role="status">正在读取项目需求…</p>}
      {result&&<>
        <header><span>{matches.length} 项需求</span>
          {result.extraction==='running'&&<span role="status">服务端正在整理需求</span>}
          {expanded.size>0&&<button className="hr-action" onClick={()=>{toggle(new Set());show(undefined)}}>全部收起</button>}
        </header>
        {result.extraction==='failed'&&<p role="status">{result.notice||'服务端暂时无法整理需求。'}</p>}
        {!matches.length&&<p role="status">{result.requirements.length?'没有匹配的需求。':'项目暂无已记录的需求。'}</p>}
      </>}
      {matches.slice(0,length).map(row=>{
        const source=row.source,session=source&&sessions.get(source.sessionId)
        const canLocate=!!session&&!session.archived
        const locate=()=>{if(source&&canLocate)openSession(source.sessionId,source.messageId)}
        const open=expanded.has(row.id),name=source?session?.title??source.sessionId:undefined
        return <article key={row.id} data-requirement={row.id}
          style={row.outlineDepth?{marginInlineStart:Math.min(5,row.outlineDepth)*15}:undefined}>
          <button className="hr-summary" aria-expanded={open} onClick={()=>expand(row.id)}
            onContextMenu={e=>menuFor(e,[
              {icon:open?ChevronDown:ChevronRight,label:open?'收起需求':'展开需求',action:()=>expand(row.id)},
              ...(source?[{label:'定位来源消息',icon:MessageSquare,disabled:!canLocate,action:locate}]:[]),
              {label:'复制需求说明',icon:Copy,action:()=>copyText(row.description)},
              {label:'复制需求编号',icon:Copy,action:()=>copyText(row.id)},
            ])}>
            {row.outlineDepth&&<CornerDownRight size={14} aria-label="延伸需求"/>}
            {open?<ChevronDown size={14}/>:<ChevronRight size={14}/>}
            <span className="hr-copy">
              <b className="truncate" title={row.title}>{row.title}</b>
              <small className="truncate">{[name,dateLabel(row.createdAt),row.runIds.length?row.runIds.length+' 次运行':''].filter(Boolean).join(' · ')}</small>
            </span>
            <small>{row.execution==='queued'?'已排队':row.execution==='starting'?'启动中':row.execution==='blocked'?'受阻':captions[row.status]}</small>
          </button>
          {open&&<div className="hr-detail">
            <h3>{row.title}</h3>
            {row.parentWork&&runs.has(row.parentWork.runId)&&<button className="hr-action"
              onClick={()=>openRun(row.parentWork!.runId,'graph')}>上级需求 · {row.parentWork.workerId} · 第 {row.parentWork.delivery} 轮</button>}
            {row.revisionOf&&runs.has(row.revisionOf)&&<button className="hr-action"
              onClick={()=>openRun(row.revisionOf!,'delivery')}>查看修改来源</button>}
            {source&&<>
              <button className="hr-action" onClick={locate} disabled={!canLocate}
                title={source.sessionId+' / '+source.messageId}>
                <MessageSquare size={14}/>{canLocate?'定位来源消息':'来源会话不可用'}
              </button>
              <p className="hr-source">{source.excerpt}</p>
            </>}
            <h4>{row.status==='confirmed'?'执行要求':'提议内容'}</h4>
            <ReferenceRun.Provider value={row.runIds.length===1?row.runIds[0]:undefined}>
              <MessageText text={row.description}/>
              {row.acceptance&&<Acceptance text={row.acceptance}/>}
            </ReferenceRun.Provider>
            {!!row.runIds.length&&<h4>关联运行</h4>}
            {row.runIds.map(id=>{
              const run=runs.get(id)
              const key=JSON.stringify([row.id,id]),visible=key===tasks
              if(!run)return <small className="hr-missing" key={id}>{id}　当前项目中没有此运行</small>
              const graph=()=>openRun(id,'graph'),delivery=()=>openRun(id,'delivery')
              return <section className="hr-run" key={id} data-run-id={id}>
                <div className="hr-run-name" onContextMenu={e=>menuFor(e,[
                  {label:'查看拓扑',icon:Network,action:graph},
                  {label:'查看交付',icon:Files,action:delivery},
                  {label:'复制运行编号',icon:Copy,action:()=>copyText(id)},
                ])}>
                  <b className="truncate" title={run.title}>{run.title}</b><small>{statusName(run.status)}</small>
                </div>
                <small>{id}</small>
                <div className="hr-tools">
                  <button className="hr-action" aria-expanded={visible} onClick={()=>show(visible?undefined:key)}>
                    <ListTree size={14}/>{visible?'收起分工':'查看分工'}</button>
                  <button className="hr-action" onClick={graph}><Network size={14}/>拓扑</button>
                  <button className="hr-action" onClick={delivery}><Files size={14}/>交付</button>
                </div>
                {visible&&<RunTasks runId={id} active={active} openRun={openRun}/>}
              </section>
            })}
          </div>}
        </article>
      })}
      {length<matches.length&&<button className="hr-action" onClick={()=>increase(n=>n+limit)}>显示更多需求</button>}
    </div>
  </>
}
