import {Activity,ChevronLeft,ChevronRight} from 'lucide-react'
import {useLayoutEffect,useRef,useState} from 'react'
import {segment} from '../api'
import {useRecordSync} from '../records/useRecordSync'
import type {HostProject} from '../types'
import {currentAction,findingText,RunTiming,WorkerTiming} from './Timing'
import {ChargeSummary,ProjectLedger,WorkerCharges} from './Charges'
import {WorkerLedger} from './WorkerLedger'
import {TestMedia} from './TestMedia'
import './compact.css'
import {money,short,type Diagnostics as Data} from './records'
import './observations.css'

type Props={
  initial?:boolean;project:HostProject;run:string;active:boolean;finished:boolean;selected?:string
  name:(id:string)=>string;inspect:(id:string)=>void;openRun:(id:string)=>void
}
type Tab='timing'|'cost'|'project'

export function Diagnostics({initial,project,run,active,finished,selected,name,inspect,openRun}:Props){
  const [opened,open]=useState(!!initial)
  const [tab,change]=useState<Tab>('timing')
  const [worker,pick]=useState<string>()
  const trigger=useRef<HTMLButtonElement>(null),back=useRef<HTMLButtonElement>(null)
  const scroll=useRef<HTMLDivElement>(null)
  const offsets=useRef(new Map<string,number>())
  const path='/runs/'+segment(run)+'/diagnostics'
  const read=useRecordSync({path,active,waitMs:finished?0:3000,refreshKey:String(finished),parse:value=>{
    const result=value as Data
    if(result?.id!==run||!Array.isArray(result.workers)||!result.usage||!result.tools)throw Error('无法核对这次运行的诊断记录。')
    return result
  }})
  const data=read.value,summary=data?.workers.find(r=>r.id===selected)
  const focus=data?.workers.find(w=>w.id===worker)
  const media=focus&&data?.active&&!finished?data.testMedia?.[focus.id]:undefined
  const alert=data?.findings[0]
  const display=(id:string)=>{
    const title=name(id)
    const number=short(id)
    return number!==id&&title.startsWith(number+'-')?title.slice(number.length+1):title
  }
  const message=read.error?'诊断记录同步失败':!data?'正在读取执行记录…':
    summary?name(summary.id)+' · '+currentAction(summary):
    alert?display(alert.worker)+' · '+findingText(alert,display):data.active?data.running+' 个实例运行中':'查看用量与交付情况'
  const key=worker||'overview'
  function jump(id:Tab){
    const panel=scroll.current
    const target=panel?.querySelector<HTMLElement>('[data-chapter="'+id+'"]')
    if(!panel||!target)return
    change(id)
    panel.scrollTop=id==='timing'?0:panel.scrollTop+target.getBoundingClientRect().top-panel.getBoundingClientRect().top-10
  }
  function reading(panel:HTMLDivElement){
    offsets.current.set(key,panel.scrollTop)
    if(worker)return
    const edge=panel.getBoundingClientRect().top+22
    const chapters=[...panel.querySelectorAll<HTMLElement>('[data-chapter]')]
    const last=panel.scrollHeight-panel.clientHeight-panel.scrollTop<3&&panel.scrollTop>0
    const viewed=last?chapters.at(-1):chapters.filter(c=>c.getBoundingClientRect().top<=edge).at(-1)
    if(viewed?.dataset.chapter)change(viewed.dataset.chapter as Tab)
  }
  useLayoutEffect(()=>{
    if(!opened||!active)return
    const panel=scroll.current
    if(panel)panel.scrollTop=offsets.current.get(key)??0
    back.current?.focus({preventScroll:true})
  },[key,opened,active])
  function select(id:string){
    if(!data?.workers.some(w=>w.id===id))return
    if(scroll.current)offsets.current.set(key,scroll.current.scrollTop)
    pick(id)
  }
  function close(){
    if(worker){pick(undefined);return}
    open(false)
    requestAnimationFrame(()=>trigger.current?.focus({preventScroll:true}))
  }
  function showRecord(id:string){
    open(false)
    pick(undefined)
    inspect(id)
  }
  if(!opened)return <button ref={trigger} className="obs-quick" aria-label={'打开运行诊断'+(summary?' · '+summary.id:'')}
    onClick={()=>{pick(summary?.id);change('timing');open(true)}} title={message}>
    <Activity size={15}/><b>运行诊断</b><span className="truncate">{message}</span><div className="spacer"/>
    {data&&<strong>{money(summary?.usage??data.usage,!!summary)}</strong>}<ChevronRight size={14}/>
  </button>
  return <section className="obs-sheet" aria-label="运行诊断" onKeyDown={e=>{
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close()}
  }}>
    <header className="obs-tabs">
      <button ref={back} className="mod-button" onClick={close}><ChevronLeft size={16}/>{worker?'返回诊断':'返回拓扑'}</button>
      {worker?<><span className="spacer"/><strong className="obs-amount truncate">{focus?money(focus.usage,true):short(worker)}</strong></>:
        <div className="obs-anchors" aria-label="跳转到诊断章节" role="group">
          {([['timing','运行诊断'],['cost','费用明细'],['project','项目账单']] as const).map(([id,title])=>
            <button key={id} aria-current={tab===id?'location':undefined} onClick={()=>jump(id)}>{title}</button>)}
        </div>}
    </header>
    <div className="obs-scroll" ref={scroll} data-scroll onScroll={e=>reading(e.currentTarget)}>
      {read.error&&<p role="alert">{data?'更新失败，保留上次结果。':''}{read.error}</p>}
      {worker&&!focus&&<p role="status">该实例暂无记录。</p>}
      {focus&&<div className="obs-focused" key={focus.id}>
        <WorkerTiming run={run} worker={focus} name={name} select={select} showRecord={()=>showRecord(focus.id)}/>
        {media&&media.checks.length>0&&media.delivery===focus.delivery&&
          <TestMedia key={media.scope} run={run} worker={focus.id} policy={media} sync={read.retry}/>}
        <WorkerCharges worker={focus}/>
      </div>}
      <div hidden={!!worker} className="obs-chapters">
        {!data&&read.loading&&<p role="status">正在读取执行记录…</p>}
        {data&&<>
          <section data-chapter="timing" aria-label="运行诊断概览">
            <RunTiming data={data} name={display} select={select}/>
          </section>
          <section data-chapter="cost" aria-label="费用明细">
            <h3>费用明细</h3>
            <ChargeSummary value={data.usage} budget={data.budget}/>
            <WorkerLedger workers={data.workers} name={display} select={select}/>
          </section>
          <section data-chapter="project" aria-label="项目账单">
            <ProjectLedger project={project} active={active&&!worker} run={run} open={id=>{
              if(id===run)jump('cost')
              else{open(false);openRun(id)}
            }}/>
          </section>
        </>}
      </div>
    </div>
  </section>
}
