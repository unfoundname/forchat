import {useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import {ArrowLeft,ArrowRight,Check,Clock3,Copy,FileCheck2,Files,MessageSquare,Network,ShieldCheck,ShieldMinus,Users} from 'lucide-react'
import {copyText,menuFor} from '../../shared/context'
import {ReferenceRun} from '../records/ProjectLinks'
import {useVersions} from './useVersions'
import {VersionPreview} from './VersionPreview'
import type {DeliveryProps,HostRun,Raw} from '../types'
import {useRunGraph} from '../graph/useRunGraph'
import {digest,object,records,string} from './versions'
import {errorText,post,segment} from '../api'
import {DeliveryFiles} from './DeliveryFiles'
import {DeliveryReport} from './DeliveryReport'
import {VersionReview} from './VersionReview'
import './delivery.css'
import './evidence.css'

type Ready=DeliveryProps&{run:HostRun}
const decisions:Record<string,string>={PASS:'通过',PARTIAL:'部分完成',FAIL:'未通过'}

function Identity({run,project,openRun,feedback,delivery,nodes}:Ready&{delivery?:Raw;nodes:Raw[]}) {
  const [copied,setCopied]=useState(false)
  const verdict=string(delivery?.verdict)
  const title=run.title||run.id
  const rejection=string(run.raw.failureReason)
  const previous=project.runs.find(item=>item.id===run.raw.revisionOf)
  const retained=project.runs.find(item=>item.id===project.acceptedRunId&&item.id!==run.id)
  const next=project.runs.filter(item=>item.raw.revisionOf===run.id)
  const review=object(delivery?.review)?delivery.review:undefined
  const reviewStatus=string(review?.status)
  const reviewText=reviewStatus==='not_started'?'独验未启动':
    reviewStatus==='queued'?'独验排队中':reviewStatus==='running'?'独验进行中':
    review?.verdict==='PASS'&&reviewStatus==='done'?'独验通过':
    review?.verdict==='FAIL'?'独验未通过':review?.verdict==='PARTIAL'?'独验未完成':reviewStatus?'独验暂无结论':''
  const ReviewIcon=reviewText==='独验通过'?ShieldCheck:ShieldMinus
  const seconds=typeof delivery?.elapsed==='number'&&delivery.elapsed>=0?Math.floor(delivery.elapsed):undefined
  const copy=async()=>{setCopied(await copyText(run.id))}
  function version(item:HostRun,label:string,forward=false){
    const Icon=forward?ArrowRight:ArrowLeft
    return <button key={item.id} className="fd-relation" onClick={()=>openRun(item.id,'delivery')}
      title={label+' · '+item.title}><Icon size={14}/><span>{label}</span><b className="truncate">{item.title||item.id}</b></button>
  }
  return <header className="fd-intro" onContextMenu={e=>menuFor(e,[
    {label:'查看运行拓扑',icon:Network,action:()=>openRun(run.id,'graph')},
    {label:'提出修改',icon:MessageSquare,action:()=>feedback(run.id,title)},
    {label:'复制运行编号',icon:Copy,action:copy},
  ])}>
    <div className="fd-title">
      <h2>{title}</h2>
      {verdict&&<span className="fd-verdict" data-verdict={verdict} title={'主控结论 '+verdict}>
        <i/>{Object.hasOwn(decisions,verdict)&&<span>{decisions[verdict]}</span>}<b>{verdict}</b>
      </span>}
    </div>
    <div className="fd-facts">
      {seconds!=null&&<span><Clock3 size={14}/>{seconds>=60?Math.floor(seconds/60)+' 分 ':''}{seconds%60} 秒</span>}
      {!!nodes.length&&<span><Users size={14}/>{nodes.length} 个实例</span>}
      {reviewText&&<span data-signer={reviewStatus} title={[string(review?.worker),string(review?.template)].filter(Boolean).join(' · ')}>
        <ReviewIcon size={15}/>{reviewText}</span>}
      <button type="button" title={run.id} aria-label={copied?'已复制':'复制运行编号'} onClick={copy} onBlur={()=>setCopied(false)}>
        {copied?<Check size={13}/>:<Copy size={13}/>}<span>{copied?'已复制':'复制运行编号'}</span>
      </button>
    </div>
    {(rejection||project.acceptedRunId===run.id||previous||next.length>0)&&<div className="fd-relations">
      {project.acceptedRunId===run.id&&<span className="fd-base"><FileCheck2 size={15}/>当前项目基准</span>}
      {rejection&&<span role="status" title={rejection}>本次交付未采纳</span>}
      {rejection&&retained&&version(retained,'保留版本')}
      {previous&&(!rejection||retained?.id!==previous.id)&&version(previous,'上次交付')}
      {next.map(item=>version(item,'后续修改',true))}
    </div>}
    {rejection&&!retained&&<p role="status" className="fd-hint">{rejection}</p>}
  </header>
}

function RunEvidence(props:Ready&{tabs:ReactNode;visible:boolean}) {
  const {run,project,openFile,active,feedback,openRun,graph:initial,refresh,tabs,visible}=props
  const state=useRunGraph(run.id,active&&visible)
  const latest=useRef(initial&&(!initial.run_id||initial.run_id===run.id)?initial:undefined)
  useLayoutEffect(()=>{if(state.graph)latest.current=state.graph},[state.graph])
  const graph=state.graph??latest.current
  const delivery=object(graph?.delivery)?graph.delivery:undefined
  const nodes=records(graph?.nodes)
  const review=object(run.raw.humanReview)?run.raw.humanReview.status:undefined
  const snapshotSha256=digest(run.raw.snapshotSha256)
  const [confirming,busy]=useState(false)
  const [problem,warn]=useState('')
  const scroll=useRef<HTMLDivElement>(null)
  function focusSection(selector:string) {
    const target=scroll.current?.querySelector<HTMLElement>(selector)
    if(target){
      target.scrollIntoView({block:'start',inline:'nearest'})
      target.focus({preventScroll:true})
    }
  }
  async function approve(){
    if(confirming||!snapshotSha256)return
    busy(true)
    warn('')
    try{
      const result=await post('/projects/'+segment(project.id)+'/runs/'+segment(run.id)+'/review',{snapshotSha256})
      if(result.status!=='approved'||result.snapshotSha256!==snapshotSha256)throw Error('验收版本已变化，请先核对。')
      refresh()
    }catch(e){warn(errorText(e))}
    finally{busy(false)}
  }
  return <div className="fd-run" hidden={!visible}>
    <div className="fd-topbar">{tabs}
      <div className="fd-toolbar">
        {delivery&&<button className="fd-action fd-jump" aria-label="跳到交付文件" title="跳到交付文件"
          onClick={()=>focusSection('.fd-files')}><Files size={16}/><span>交付文件</span></button>}
        <button className="fd-action" aria-label="运行拓扑" title="运行拓扑" onClick={()=>openRun(run.id,'graph')}>
          <Network size={16}/><span>运行拓扑</span>
        </button>
        {review==='approved'?<span className="fd-action"><FileCheck2 size={15}/>用户已验收</span>:
          project.capabilities?.humanReview===true&&snapshotSha256&&graph?.finished===true&&delivery?.verdict==='PASS'&&
          !string(run.raw.failureReason)&&!project.archived&&
          <button className="fd-action" disabled={confirming||!!state.error} onClick={approve}>
            <FileCheck2 size={15}/>{confirming?'正在核对版本':'验收通过'}
          </button>}
        <button className="fd-action fd-change" aria-label="提出修改" title="提出修改"
          onClick={()=>feedback(run.id,run.title||run.id)}><MessageSquare size={15}/><span>提出修改</span></button>
      </div>
    </div>
    <div className="fd-list fd-scroll" data-scroll ref={scroll}>
      <div className="fd-sheet" tabIndex={-1}>
        <Identity {...props} delivery={delivery} nodes={nodes}/>
        {problem&&<p role="alert">{problem}</p>}
        {state.error&&<p role="alert">{state.error}{graph?'　当前显示上次读取的记录。':''}
          <button onClick={state.refresh}>重试读取交付记录</button></p>}
        <div className="fd-columns">
          <div className="fd-primary">
            {delivery?<ReferenceRun.Provider value={run.id}>
              <DeliveryReport delivery={delivery} nodes={nodes} run={run} feedback={feedback}/>
            </ReferenceRun.Provider>:!state.error&&<p className="fd-hint" role="status">{state.loading?'正在读取交付记录…':'此轮还没有交付记录。'}</p>}
          </div>
          <DeliveryFiles delivery={delivery} active={active&&visible} runId={run.id} openFile={openFile}
            returnToSummary={()=>focusSection('.fd-sheet')}/>
        </div>
      </div>
    </div>
  </div>
}

function DeliveryView(props:DeliveryProps) {
  const [tab,select]=useState(props.run?'delivery':'versions')
  const {run,project}=props
  const catalog=useVersions(project.id,props.active&&!!run&&project.capabilities?.projectPreviews===true,project.acceptedRunId)
  const preview=run&&catalog.accepted.find(item=>item.runId===run.id&&item.canPreview)
  const onDelivery=tab==='delivery'||tab==='preview'&&!preview
  const tabs=run&&<div className="switcher" role="group" aria-label="交付范围">
    <button aria-pressed={onDelivery} onClick={()=>select('delivery')}>本次交付</button>
    <button aria-pressed={tab==='versions'} onClick={()=>select('versions')}>项目版本</button>
    {preview&&<button aria-pressed={tab==='preview'} onClick={()=>select('preview')}>网页预览</button>}
  </div>
  return <section className="host-delivery" aria-label={tab==='versions'?'项目版本':'运行交付'}>
    {run&&<RunEvidence {...props} run={run} visible={onDelivery} tabs={onDelivery?tabs:null}/>}
    {!onDelivery&&tabs}
    {(tab==='versions'||!run)&&<VersionReview {...props}/>}
    {preview&&<VersionPreview item={preview} project={project} visible={tab==='preview'} active={props.active}
      sync={catalog.refresh} feedback={props.feedback}/>}
  </section>
}

export function LiveDelivery(props:DeliveryProps) {
  return <DeliveryView key={JSON.stringify([props.project.id,props.run?.id])} {...props}/>
}
