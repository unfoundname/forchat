import {useLayoutEffect,useMemo,useRef,useState} from 'react'
import {ChevronDown,ChevronRight,Copy,Network} from 'lucide-react'
import {IconButton} from '../../shared/ui'
import {copyText,menuFor} from '../../shared/context'
import {projectGraph,statusName} from '../graph/projection'
import {useRunGraph} from '../graph/useRunGraph'
import {AcceptanceDetails} from '../graph/AcceptanceDetails'
import type {ViewRun} from '../types'
import {MessageText} from '../chat/MessageText'
import {ReferenceRun} from './ProjectLinks'

// A confirmed task can have several attempts. Show actual child assignments
// for the selected run only. Never infer a requirement relationship from text.
export function RunTasks({runId,active,openRun}:{runId:string;active:boolean;openRun:ViewRun}) {
  const {graph:snapshot,error,loading,refresh}=useRunGraph(runId,active)
  // Keep the outline's height while its tab is hidden and unsubscribed, so
  // the shared workspace can restore the original reading position.
  const last=useRef(snapshot)
  useLayoutEffect(()=>{if(snapshot)last.current=snapshot},[snapshot])
  const graph=snapshot??last.current
  const model=useMemo(()=>graph&&projectGraph(runId,graph.nodes,true),[runId,graph])
  const [closed,collapse]=useState(new Set<string>())
  const [selected,select]=useState<string>()
  const issue=error||model?.error
  if(!model?.workers)return <p role={issue?'alert':'status'}>{issue||'正在读取派工记录…'}
    {issue&&<button className="hr-action" disabled={loading} onClick={refresh}>重试</button>}</p>
  const {tree,instances,missing}=model
  if(!model.workers.length)return <p>本次运行暂未返回 Worker 实例。</p>
  const toggle=(id:string)=>collapse(prev=>{
    const next=new Set(prev)
    if(next.has(id))next.delete(id)
    else next.add(id)
    return next
  })
  function node(id:string,depth:number):React.ReactNode {
    const worker=instances.get(id)!
    const kids=tree.children.get(id)
    const expanded=!closed.has(id)
    const title=tree.labels.get(id)??worker.name
    const goal=typeof worker.raw.workTitle==='string'?worker.raw.workTitle:worker.task
    return <li key={id} data-instance={id}>
      <div className="hr-branch" style={{paddingLeft:Math.min(8,depth)*11}}
        onContextMenu={e=>menuFor(e,[
          {label:'查看运行拓扑',icon:Network,action:()=>openRun(runId,'graph')},
          {label:'复制实例编号',icon:Copy,action:()=>copyText(id)},
          ...(worker.task?[{label:'复制派工原文',icon:Copy,action:()=>copyText(worker.task)}]:[]),
        ])}>
        {kids?<IconButton label={(expanded?'收起':'展开')+title+'的下级'} size={13}
          icon={expanded?ChevronDown:ChevronRight} aria-expanded={expanded} onClick={()=>toggle(id)}/>:<span className="hr-leaf"/>}
        <button className="hr-worker" aria-expanded={selected===id} title={worker.task||id}
          onClick={()=>select(selected===id?undefined:id)}>
          <span className="truncate">{goal||title}</span>
          <small className="truncate">{title}{worker.delivery?' · 第 '+worker.delivery+' 轮交付':''}{missing.has(id)?' · 上级记录缺失':''}</small>
          <small>{statusName(worker.status)}</small>
        </button>
      </div>
      {selected===id&&<div className="hr-worker-detail">
        <small>{id} · {worker.template}</small>
        <ReferenceRun.Provider value={runId}>
          <MessageText text={worker.task}/>
          {worker.action&&worker.action!==worker.task&&<MessageText text={worker.action}/>}
          {worker.summary&&worker.summary!==worker.action&&<MessageText text={worker.summary}/>}
        </ReferenceRun.Provider>
        <AcceptanceDetails worker={worker}/>
      </div>}
      {kids&&expanded&&<ul>{kids.map(child=>node(child.id,depth+1))}</ul>}
    </li>
  }
  return <div className="hr-workers" aria-label="运行派工记录">
    {issue&&<p role="alert">{issue}　保留上次读取的派工记录。</p>}
    <ul>{tree.roots.map(root=>node(root.id,0))}</ul>
  </div>
}
