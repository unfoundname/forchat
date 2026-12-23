import {useRef,useState} from 'react'
import {ArrowUpRight,Boxes,ChevronRight,Clock3,CornerDownRight,GitCommitHorizontal,CircleAlert} from 'lucide-react'
import {IssueList} from './IssueList'
import {DisclosureSummary} from '../Disclosure'
import {timeLabel} from '../graph/projection'
import {count,duration,phases,ratio,short,verdict,type Assignment,type Diagnostics,type Finding,type Operations} from './records'

const outcomes:Record<string,string>={ok:'成功',failed:'执行失败',invalid:'参数无效',denied:'被拒绝',pending:'待处理',unknown:'未知'}
const actions:Record<string,string>={command_failed:'命令未达预期',expected_negative:'符合预期的负测',check_failed:'测试未通过',
  check_unavailable:'检查无法执行',receipt_invalid:'回执失效',passed:'通过',failed:'未通过'}
const delta:Record<string,string>={same:'提交内容相同',docs:'只改文档',tests:'只改测试文件',docsTests:'文档和测试文件',other:'含其他文件变更'}

export function ToolResults({stats}:{stats:Operations}){
  const {execution:ex,actions:result}=stats
  const cols=['ok','failed','invalid','denied','pending','unknown']
  const header=(fields:string[])=><tr>{fields.map(k=><th scope="col" key={k}>{outcomes[k]??actions[k]??k}</th>)}</tr>
  const effects=['command_failed','check_failed','expected_negative']
  return <section className="obs-block obs-tools">
    <h3 title="成功次数 ÷（成功次数 + 执行失败次数）">工具执行成功率 <strong>{ratio(stats.successRate)}</strong></h3>
    <div className="obs-table-wrap" data-scroll>
      <table aria-label="工具执行结果">
        <thead>{header(cols)}</thead>
        <tbody><tr>{cols.map(k=><td key={k} data-outcome={k}>{count(ex[k]??0)}</td>)}</tr></tbody>
      </table>
      <table aria-label="命令和检查结果">
        <thead>{header(effects)}</thead>
        <tbody><tr>{effects.map(k=><td key={k}>{count(result[k]??0)}</td>)}</tr></tbody>
      </table>
    </div>
    {stats.unpaired>0&&<small>未配对 {stats.unpaired}</small>}
    {stats.byTool.length>0&&<details>
      <DisclosureSummary>工具明细 <small>{count(stats.paired)} 次已配对</small></DisclosureSummary>
      <div className="obs-table-wrap" data-scroll>
        <table aria-label="按工具查看"><thead>{header(['工具','调用','成功率','耗时',...cols,...effects])}</thead>
          <tbody>{stats.byTool.map(t=><tr key={t.name}><th scope="row">{t.name}</th><td>{count(t.paired)}</td>
            <td>{ratio(t.successRate)}</td><td>{duration(t.seconds)}</td>
            {cols.map(k=><td key={k}>{count(t.execution[k]??0)}</td>)}
            {effects.map(k=><td key={k}>{count(t.actions[k]??0)}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
    </details>}
  </section>
}

export function currentAction(w:Assignment){
  if(w.phase==='inactive')return w.verdicts[String(w.delivery)]?verdict(w.verdicts[String(w.delivery)]):w.ended?'已结束':'暂无活动'
  if(w.phase==='waiting')return w.currentTarget?'等待 '+short(w.currentTarget):'等待下级'
  if(w.phase==='tools'&&w.currentTool)return w.currentTool
  return phases[w.phase]||'运行中'
}

export function findingText(n:Finding,name:(key:string)=>string=short){
  const target=n.target?name(n.target):'下级'
  switch(n.kind){
    case 'solo':return '当前仅此实例执行，'+target+' 已等待 '+duration(n.seconds)+'，空余 '+n.available+' 个并发位'
    case 'singleWait':return n.count+' 次只等 '+target+'，累计 '+duration(n.seconds)
    case 'waiting':return '正在等 '+target+'，已持续 '+duration(n.seconds)
    case 'packages':return '打包 '+n.count+' 次，累计 '+duration(n.seconds)
    case 'toolFaults':return n.tool+' 执行失败 '+n.count+' 次'
    case 'longTool':return n.tool+' 已执行 '+duration(n.seconds)
    case 'quiet':return (n.tool?n.tool+' · ':'')+duration(n.seconds)+' 没有新的执行事件'
    case 'queue':return '已排队 '+duration(n.seconds)
    case 'followups':return '已续派 '+n.count+' 次'
    default:return '查看执行记录'
  }
}

type Links={name:(id:string)=>string;select:(id:string)=>void}
function TimeBar({worker:w}:{worker:Assignment}){
  return <div className="obs-track" aria-hidden="true">{Object.keys(phases).map(k=>
    w.times[k]>0?<i key={k} data-part={k} style={{flexGrow:w.times[k]}} title={phases[k]+' '+duration(w.times[k])}/>:null)}</div>
}
function Key({times}:{times?:Record<string,number>}){
  return <div className="obs-legend">{Object.keys(phases).filter(k=>times?times[k]>0:!['operator','paused','queued'].includes(k)).map(k=>
    <span key={k}><i data-part={k}/>{phases[k]} {times&&<b>{duration(times[k])}</b>}</span>)}</div>
}

export function RunTiming({data,name,select}:Links&{data:Diagnostics}){
  const [expanded,expand]=useState(false)
  const head=useRef<HTMLHeadingElement>(null)
  function notice(item:Finding){
    const Icon=item.kind==='packages'?Boxes:item.kind==='toolFaults'?CircleAlert:Clock3
    return <button className="obs-line obs-row obs-notice" key={[item.worker,item.kind,item.target,item.tool].join('/')}
      onClick={()=>select(item.worker)}>
      <Icon size={16}/><b className="truncate" title={item.worker}>{name(item.worker)}</b><span>{findingText(item,name)}</span><span className="spacer"/><ChevronRight size={14}/>
    </button>
  }
  const findings=data.findings
  return <div className="obs-overview">
    <div className="obs-situation">
    <div className="obs-line obs-headline">
      <strong>{duration(data.elapsed)}</strong>
      <span>{data.active?'运行中':'运行耗时'}</span>
    </div>
    <div className="obs-legend">
      {data.active&&<><span>在岗 <b>{data.running}</b></span><span>排队 <b>{data.queued}</b></span></>}
      {data.capacity&&<><span>执行中 <b>{data.capacity.running}</b></span><span>空余并发位 <b>{data.capacity.available}</b></span></>}
      <span>首次派工 <b>{duration(data.firstDispatch)}</b></span><span>在岗峰值 <b>{data.peak}</b></span>
      {data.limit!=null&&<span>本轮上限 <b>{data.limit}</b></span>}
    </div>
    {findings.length>0&&<section className="obs-block">
      <h3 ref={head}>值得关注 <small>{findings.length} 项</small></h3>
      {(expanded?findings:findings.slice(0,3)).map(notice)}
      {findings.length>3&&<button className="obs-show-more" aria-expanded={expanded} onClick={()=>{
        if(expanded)head.current?.scrollIntoView({block:'nearest'})
        expand(!expanded)
      }}>{expanded?'收起，保留前 3 项':'展开其余 '+(findings.length-3)+' 项'}</button>}
    </section>}
    </div>
    <section className="obs-block obs-distribution">
      <h3>时间分布 <small tabIndex={0} title={data.completed?
        '内部 Worker 首轮通过 '+data.firstPass+'/'+data.completed+'，最终通过 '+data.finalPass+'/'+data.completed:undefined}>
        {data.workers.length} 个实例</small></h3>
      <Key/>
      {data.workers.map(w=><button key={w.id} className="obs-row obs-timing" onClick={()=>select(w.id)}>
        <span className="truncate" title={w.id+' · '+name(w.id)}>{name(w.id)}</span>
        <span className="truncate obs-current" data-phase={w.phase} title={currentAction(w)+' '+duration(w.singleSeconds??w.phaseSeconds)}>{currentAction(w)}</span>
        <TimeBar worker={w}/>
        <b>{duration(w.accounted)}</b>
      </button>)}
    </section>
    <ToolResults stats={data.tools}/>
  </div>
}

export function WorkerTiming({worker:w,select,name,showRecord,run}:Links&{worker:Assignment;run:string;showRecord:()=>void}){
  return <>
    <div className="obs-line"><h3 className="truncate" title={w.id}>{name(w.id)}</h3>
      <span className="spacer"/><button className="mod-button" onClick={showRecord}>查看原记录<ArrowUpRight size={14}/></button></div>
    <div className="obs-line obs-instance-status">
      <b data-status={w.running?'running':w.verdicts[String(w.delivery)]}>{currentAction(w)}</b>
      <span>{w.id} · {w.template}</span>{w.running&&<small>{duration(w.singleSeconds??w.phaseSeconds)}</small>}
    </div>
    <section className="obs-block">
      <h3>在岗时间 <strong>{duration(w.accounted)}</strong></h3>
      <TimeBar worker={w}/><Key times={w.times}/>
      <div className="obs-legend">
        <span>续派 <b>{w.follows}</b></span><span>关联返修 <b>{w.repairs}</b></span>
        {w.peakChildren>0&&<span>直属并发峰值 <b>{w.peakChildren}</b></span>}
        {w.review&&<span>首次独验 <b>{verdict(w.review.verdict)}</b></span>}
      </div>
      {Object.keys(w.repairSources).length>0&&<div className="obs-caption">{Object.entries(w.repairSources).map(([n,k])=>
        '第 '+n+' 轮'+({merge:'合入预检退回',report:'接续未通过的报告',review:'关联独验意见',routed:'由上级退回',checks:'关联失败检查'} as Record<string,string>)[k]).join(' · ')}</div>}
      {w.waits.map(entry=><button className="obs-row obs-line" key={entry.target} onClick={()=>select(entry.target)}>
        <CornerDownRight size={15}/><span>只等 {short(entry.target)} · {entry.calls} 次</span>
        <span className="spacer"/><b>{duration(entry.seconds)}</b><ChevronRight size={14}/></button>)}
    </section>
    {!!w.mergeChecks?.length&&<section className="obs-block" aria-label="合入预检">
      <h3>合入预检</h3>
      {w.mergeChecks.map((c,i)=><div className="obs-line obs-package" key={c.at+'-'+i}>
        <span className="truncate" title={c.name}>第 {c.delivery} 轮 · {c.name}</span>
        <span className="spacer"/>
        <span>{c.commit.slice(0,8)}</span>
        <b>{({passed:'通过',check_failed:'未通过',inputs_changed:'输入已变'} as Record<string,string>)[c.status]??'未完成'}</b>
      </div>)}
      <div className="obs-caption">提前检查关键路径，最终结果以整合验收和独验为准。</div>
    </section>}
    {w.packages.length>0&&<section className="obs-block">
      <h3>打包记录 <small>{w.packages.length} 次</small></h3>
      {w.packages.map((p,i)=><div className="obs-line obs-package" key={i}>
        <small>{timeLabel(p.at)}</small>
        <span title={p.commit}><GitCommitHorizontal size={13}/>{p.commit?.slice(0,8)??'未记录'}</span>
        <span>{p.action!=='passed'?'未通过':p.delta?delta[p.delta]:i===0?'首次打包':'无可比记录'}</span>
        <div className="spacer"/><b>{duration(p.seconds)}</b></div>)}
    </section>}
    <ToolResults stats={w.tools}/>
    {w.issues.length>0&&<IssueList run={run} worker={w} actions={actions} outcomes={outcomes}/>}
  </>
}
