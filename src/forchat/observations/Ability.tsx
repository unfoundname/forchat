import {ArrowUpRight,ChevronRight} from 'lucide-react'
import type {Definition} from '../../studio/types'
import {DisclosureSummary} from '../Disclosure'
import {category,duration,money,price,ratio,stamp,verdict,type Fraction,type Profile,type Summary} from './records'
import './observations.css'

const rate=(v:Fraction)=>v.total?ratio(v.rate)+' ('+v.passed+'/'+v.total+')':'暂无样本'
const average=(v:number|null)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:2})
const costs=(s:Summary)=>s.avgCosts.map(c=>price(c.currency,c.amount,true)).join(' / ')||'—'

export function CompareWorkers({workers,choose,selected,profiles,loading}:{
  workers:Definition[];choose:(id:string)=>void;selected?:string;profiles:Record<string,Profile>;loading:boolean
}){
  if(!workers.length)return <p className="mod-empty">没有匹配的 Worker</p>
  return <div className="obs-compare" data-scroll>
    <div className="obs-band obs-list-title"><span>模板</span><span>样本</span><span>首次独验</span><span>平均返修</span>
      <span>平均交付</span><span>平均费用</span></div>
    {workers.map(w=>{
      const p=profiles[w.id]
      return <button key={w.id} className="obs-band" aria-pressed={selected===w.id} onClick={()=>choose(w.id)}>
        <span className="obs-name"><b className="truncate">{w.name}</b><small className="truncate">{w.group||w.description}</small></span>
        {p?<><span>{p.samples}</span>
          <span title={rate(p.firstReview)}>{ratio(p.firstReview.rate)}</span>
          <span>{average(p.avgRepairs)}</span><span>{duration(p.avgElapsed)}</span><span>{costs(p)}</span></>:
          <span className="obs-empty">{loading?'索引中':'暂无可比样本'}</span>}<ChevronRight size={14}/>
      </button>
    })}
    <p>按工作流和生效模板匹配已结束的运行，每个实例算一个样本。点击模板可查看交付、同类需求和协调记录。</p>
  </div>
}

function Stat({label,value}:{label:string;value:string}){
  return <div className="obs-line"><span>{label}</span><span className="spacer"/><b>{value}</b></div>
}
function Split({label,group}:{label:string;group:Profile['groups']}){
  return <details>
    <DisclosureSummary>{label}</DisclosureSummary>
    {group.map(p=><div className="obs-profile-series" key={p.key}>
      <strong>{category[p.key]||p.key} · {p.samples} 个实例</strong>
      {p.firstPass.total>0&&<Stat label="首轮交付通过" value={rate(p.firstPass)}/>}
      {p.firstReview.total>0&&<Stat label="首次独验通过" value={rate(p.firstReview)}/>}
      <Stat label="平均交付" value={duration(p.avgElapsed)}/>
      <Stat label="平均费用" value={costs(p)}/>
    </div>)}
  </details>
}
export function Ability({profile:p,pending,openRun}:{profile?:Profile;pending:boolean;openRun?:(id:string)=>void}){
  return <section className="obs-profile">
    <h3>历史表现 {p&&<small>{p.runs} 次运行 · {p.samples} 个实例</small>}</h3>
    {!p?<p className="obs-caption">{pending?'正在核对历史运行…':'暂无使用同一模板且有模型输入回执的已结束实例。'}</p>:<>
      {p.firstPass.total>0&&<>
        <Stat label="首次独验通过" value={rate(p.firstReview)}/>
        <Stat label="首轮交付通过" value={rate(p.firstPass)}/>
        <Stat label="最终交付通过" value={rate(p.finalPass)}/>
        <Stat label="平均关联返修" value={average(p.avgRepairs)+' 次'}/>
      </>}
      {p.reviewsGiven>0&&<Stat label="独验已出结论" value={p.reviewsReported+'/'+p.reviewsGiven}/>}
      <Stat label="平均续派" value={average(p.avgFollowups)+' 次'}/>
      <Stat label="平均交付耗时" value={duration(p.avgElapsed)}/>
      <Stat label="平均执行耗时" value={duration(p.avgActive)}/>
      {p.avgCosts.length?p.avgCosts.map(c=><Stat key={c.currency} label={'平均费用 · '+c.samples+' 个实例'} value={price(c.currency,c.amount,true)}/>):
        <Stat label="平均费用" value="缺少完整回执"/>}
      {p.lead.samples>0&&<section className="obs-block">
        <h3>拆分与协调 <small>{p.lead.samples} 个实例</small></h3>
        <Stat label="平均直属分工数" value={average(p.lead.avgChildren)}/>
        <Stat label="平均直属并发峰值" value={average(p.lead.avgPeak)}/>
        <Stat label="直属交付通过" value={rate(p.lead.childPass)}/>
        <Stat label="平均等待" value={duration(p.lead.avgWait)}/>
      </section>}
      <Split label="按首派验收要求" group={p.groups}/>
      <Split label="按模型" group={p.models}/>
      <details>
        <DisclosureSummary>近期样本</DisclosureSummary>
        {p.recent.map(r=>{
          const info=<><b>{r.worker} · {r.model}</b>
            <small>{stamp(r.ended)} · {duration(r.elapsed)} · {money(r.usage,true)}</small>
            <small>{r.reviewer?'独验结论':'最终交付'} {verdict(r.final)} · 续派 {r.revisions} 次</small>
            <small>{r.run}</small></>
          return openRun?<button key={r.run+r.worker} className="obs-row obs-line" onClick={()=>openRun(r.run)}>
            <span className="obs-sample">{info}</span><ArrowUpRight size={14}/></button>:
            <div className="obs-sample" key={r.run+r.worker}>{info}</div>
        })}
      </details>
      <details>
        <DisclosureSummary>统计口径</DisclosureSummary>
        <p className="obs-caption">只比较同一工作流的同名、同定义模板。首轮交付来自实例自己的报告。首次独验只计明确复核该需求的首次结论。审查者指出问题不算自身交付失败。</p>
        <p className="obs-caption">交付耗时从首次启动到最后结束。执行耗时不含轮次间隔、人工接管、排队和暂停。均价只计费用完整的同币种实例。返修包括未通过后续派、明确退回，以及续派中提到上级失败的检查或独验。它反映返修负担，不代表缺陷责任。</p>
      </details>
    </>}
  </section>
}
