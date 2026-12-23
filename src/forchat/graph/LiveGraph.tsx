import {useEffect,useMemo,useRef,useState} from 'react'
import { ClipboardList, ChevronsDownUp, ChevronsUpDown, Files, History, ListTree, MessageSquare, Network, Route, Search, SquareTerminal } from 'lucide-react'
import { IconButton } from '../../shared/ui'
import {workerTerminals} from '../development/workspace'
import { Locator } from '../../topology/Locator'
import type { GraphProps, Raw } from '../types'
import {Diagnostics} from '../observations/Diagnostics'
import { TaskBoard,hasBoard } from './TaskBoard'
import { LiveCanvas } from './LiveCanvas'
import { RunCommands } from './Commands'
import { GraphDetails } from './GraphDetails'
import { mergeGraph, useRunGraph } from './useRunGraph'
import { projectGraph,problem,statusName,string } from './projection'
import '../../topology/graph.css'
import './liveGraph.css'

export {useRunGraph} from './useRunGraph'
type LiveGraphProps=GraphProps & {initialDiagnostics?:boolean;frozenGraph?:Raw;focusWorker?:(id:string,delivery?:number)=>void;openTerminal?:(id:string)=>void}
export function LiveGraph(props:LiveGraphProps){
  return <GraphView key={props.run.id} {...props}/>
}

function GraphView({initialDiagnostics,project,run,active,refresh,openRun,discuss,onGraph,frozenGraph,extendWork,openTerminal,focusWorker}:LiveGraphProps){
  const source=useRunGraph(run.id,active)
  const last=useRef(source.graph)
  const callback=useRef({onGraph,refresh})
  callback.current={onGraph,refresh}
  useEffect(()=>{
    if(!source.graph)return
    const previous=last.current
    last.current=source.graph
    callback.current.onGraph?.(run.id,source.graph)
    if(previous&&(previous.executor_status!==source.graph.executor_status||previous.finished!==source.graph.finished))callback.current.refresh()
  },[source.graph,run.id])
  const frozen=useMemo(()=>frozenGraph&&mergeGraph(undefined,frozenGraph),[frozenGraph])
  const graph=active?source.graph??last.current:frozen??last.current
  const [target,choose]=useState<string>()
  const [round,selectRound]=useState<number>()
  const [events,show]=useState(false)
  const [board,showBoard]=useState(false)
  const available=hasBoard(graph)
  const onBoard=board&&available
  const [task,mode]=useState(false)
  const [search,find]=useState(false)
  const [issues,filter]=useState(false)
  const [token,center]=useState(0)
  const [open,expand]=useState<Set<string>>()
  const [replacements,setReplacements]=useState(new Map<string,string>())
  const model=useMemo(()=>graph&&projectGraph(run.id,graph.nodes,task),[run.id,graph?.nodes,task])
  const workCounts=graph?.workCounts as {product:number;inspection:number}|undefined
  const executor=string(graph?.executor_status)
  const terminal=graph?.finished===true||executor==='finished'
  const failure=run.raw.failureReason
  const error=source.error||model?.error
  const worker=model?.instances?.get(target??'')
  const shell=worker&&workerTerminals(project).filter(t=>t.run===run.id&&t.worker===worker.id&&
    (!(round??worker.delivery)||t.delivery===(round??worker.delivery))).at(-1)
  const selected=!!worker||events
  const transfers=useMemo(()=>{
    const links=new Map(replacements)
    for(const n of graph?.nodes??[])if(typeof n.id==='string'&&typeof n.replacedBy==='string')links.set(n.id,n.replacedBy)
    return links
  },[graph?.nodes,replacements])
  const groupIds=model?.tree?.groups??[]
  const visible=useMemo(()=>open??new Set((model?.workers?.length??0)<=9?groupIds:[]),[open,model])
  const problems=model?.workers?.some(problem)
  function inspect(id:string){
    if(!model?.instances?.has(id))return
    showBoard(false)
    if(issues&&!problem(model.instances.get(id)!))filter(false)
    show(false)
    selectRound(undefined)
    choose(id)
    focusWorker?.(id,model.instances.get(id)?.delivery)
    center(n=>n+1)
  }
  function close(){showBoard(false);choose(undefined);selectRound(undefined);show(false)}
  function sync(){source.refresh();refresh()}
  function replace(oldId:string,newId:string) {
    setReplacements(rows=>new Map(rows).set(oldId,newId))
    choose(newId);selectRound(undefined);show(false);filter(false);center(n=>n+1)
  }
  const previous=string(run.raw.retryOf)
  const retried=project.runs.find(r=>r.raw.retryOf===run.id)
  const hasSource=project.sessions.some(s=>!s.archived&&s.id===(run.sourceSessionId??run.sessionId))
  const action=run.status==='review'?'去验收':terminal?'查看交付':'交付与证据'
  return <section className="topology branched live-graph" aria-label="运行拓扑" data-run-id={run.id}
      data-revision={graph?.revision} data-executor={executor} data-details={selected}>
    <div className="graph-head">
      <strong className="truncate" title={run.title+' · '+run.id}>{run.title||run.id}</strong>
      {hasSource&&<button className="live-link" onClick={discuss} aria-label="打开来源会话" title="打开来源会话">
        <MessageSquare size={15}/><span>会话</span>
      </button>}
      <button className="live-link" title="查看交付与证据" aria-label="查看交付与证据" onClick={()=>openRun(run.id,'delivery')}>
        <Files size={15}/><span>{action}</span>
      </button>
      <span className="spacer"/>
      <IconButton label={task?'Worker 视角':'需求视角'} aria-pressed={task} icon={task?Network:ListTree}
        title={task?'显示全部实例和历史负责人':'仅显示当前需求与检验'}
        onClick={()=>{close();filter(false);mode(!task)}}/>
    </div>
    <div className="live-status">
      {openTerminal&&shell&&<button className="live-link" aria-label={'打开 '+shell.worker+' 的终端'}
        onClick={()=>openTerminal(shell.id)}><SquareTerminal size={15}/>{shell.control==='operator'?'返回终端':'终端'}</button>}
      {extendWork&&worker&&worker.delivery&&worker.raw.workId&&!worker.raw.reviewOf&&!worker.raw.replacedBy&&
        project.capabilities?.workLinks===true&&(!round||round===worker.delivery)?
        <button className="live-link" onClick={()=>extendWork({runId:run.id,workerId:worker.id,delivery:worker.delivery!},
            worker.task||worker.name)}>添加子需求</button>:null}
      <small title={run.id}>{statusName(executor||run.status)}
        {workCounts?' · '+workCounts.product+' 项需求'+(workCounts.inspection?' · '+workCounts.inspection+' 项检验':''):
          model?.requirements?' · '+model.workers.filter(w=>!w.raw.reviewOf).length+' 项需求':''}
        {graph?' · '+graph.nodes.length+' 个实例':''}</small>
      {previous&&<button className="live-link" title={previous} onClick={()=>openRun(previous,'graph')}>原任务</button>}
      {retried&&<button className="live-link" title={retried.id} onClick={()=>openRun(retried.id,'graph')}>重试记录</button>}
      <span className="spacer"/>
      {available&&<button className="live-link" aria-pressed={onBoard} onClick={()=>{close();showBoard(!onBoard)}}>
        {onBoard?<Network size={14}/>:<ClipboardList size={14}/>}{onBoard?'返回拓扑':'共享任务板'}
      </button>}
      {(problems||issues)&&<IconButton icon={Route} size={15} label={issues?'显示完整拓扑':'仅异常路径'} aria-pressed={issues}
        onClick={()=>{filter(!issues);close()}}/>}
      {!!groupIds.length&&!issues&&<IconButton size={15} icon={groupIds.every(id=>visible.has(id))?ChevronsDownUp:ChevronsUpDown}
        label={groupIds.every(id=>visible.has(id))?'收起分支':'全部展开'}
        onClick={()=>{close();expand(new Set(groupIds.every(id=>visible.has(id))?[]:groupIds))}}/>}
      <IconButton icon={Search} size={15} label="定位节点" disabled={!model?.workers?.length} onClick={()=>find(true)}/>
      <IconButton icon={History} size={15} label="运行时间线" aria-pressed={events} disabled={!graph} onClick={()=>{close();show(!events)}}/>
    </div>
    {graph?.reconnecting===true&&!terminal&&<div className="live-info" role="status">模型连接中断，正在自动重连。已完成的步骤会保留。</div>}
    {project.capabilities?.runDiagnostics===true&&<Diagnostics initial={initialDiagnostics} run={run.id} project={project} active={active}
      selected={worker?.id} finished={terminal} inspect={inspect} openRun={openRun}
      name={id=>model?.instances?.get(id)?.name||id}/>}
    {error&&<div className="live-info" role="alert">{graph&&'更新失败，保留上次读取结果。'}{error}
      <button onClick={sync}>重试读取</button></div>}
    {typeof failure==='string'&&failure&&<div className="live-info">{failure}</div>}
    {source.loading&&!graph&&<div className="live-empty" role="status">正在读取运行拓扑…</div>}
    {!active&&!graph&&<div className="live-empty" role="status">暂停观察中，恢复后可查看此运行的拓扑</div>}
    {model?.instances&&graph&&<>
      {model.missing.size>0&&<div className="live-info">有 {model.missing.size} 个实例缺少父级记录，暂时单独显示。</div>}
      <div className="live-graph-body">
        {onBoard?<TaskBoard graph={graph} inspect={inspect}/>:<div className="live-canvas">
          <LiveCanvas projection={model} workerId={worker?.id} inspect={inspect} task={task} issueOnly={issues}
            centerToken={token} expanded={visible} expand={expand} executor={executor}/>
        </div>}
        {selected&&<GraphDetails key={target??'events'} projection={model} timeline={graph.timeline} control={shell?.control}
          worker={worker} replacements={transfers} inspect={inspect} close={close} round={round} choose={selectRound}/>}
      </div>
      <RunCommands run={run} projectId={project.id} executor={executor} finished={terminal}
        guarded={project.capabilities?.targetedInput===true}
        worker={(!round||worker?.delivery===round)&&!worker?.raw.replacedBy?worker:undefined}
        disabled={!active||!!error||source.loading||project.archived} onRefresh={sync} onRetry={id=>openRun(id,'graph')} onReplace={replace}/>
      {search&&(active||frozen)&&<Locator workers={model.workers} names={model.tree.labels}
        status={w=>statusName(model.instances.get(w.id)!.status)}
        choose={w=>{find(false);inspect(w.id)}} dismiss={()=>find(false)}/>}
    </>}
  </section>
}
