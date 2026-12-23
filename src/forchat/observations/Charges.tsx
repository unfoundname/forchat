import {useState} from 'react'
import {ArrowUpRight,ChevronRight,ChevronLeft,ReceiptText} from 'lucide-react'
import {DisclosureSummary} from '../Disclosure'
import {segment} from '../api'
import {statusName} from '../graph/projection'
import {useRecordSync} from '../records/useRecordSync'
import type {HostProject} from '../types'
import {Heatmap} from './Heatmap'
import {count,money,price,ratio,stamp,type Assignment,type Charge,type Ledger,type Diagnostics} from './records'

const phases:Record<string,string>={first:'首笔',continued:'连续请求',followup:'续派首笔',summary:'压缩摘要',afterCompact:'压缩后首笔'}
const colors=['hit','miss','unknown','output'] as const
const labels={hit:'缓存命中',miss:'未命中',unknown:'缓存状态未知',output:'输出'}

export function ChargeSummary({value,compact=false,budget}:{value:Charge;compact?:boolean;budget?:Diagnostics['budget']}){
  return <div className="obs-bill">
    <div className="obs-line">
      <strong className="obs-amount">{money(value,compact)}</strong>
      <span>{count(value.requests)} 笔回执</span><span className="spacer"/>
      <span>{count(value.tokens)} token</span>
    </div>
    {!!value.tokens&&<>
      <div className="obs-track" aria-hidden="true">{colors.filter(key=>value[key]>0).map(key=>
        <i key={key} data-part={key} style={{flexGrow:value[key]}}/>)}</div>
      <div className="obs-legend">{colors.filter(k=>value[k]||k!=='unknown').map(key=>
        <span key={key}><i data-part={key}/>{labels[key]} <b>{count(value[key])}</b></span>)}</div>
      <div className="obs-input-totals"><span>输入 <b>{count(value.input)}</b></span>
        <span>{value.unknown?'已知输入的':''}缓存命中率 <b>{ratio(value.hitRate)}</b></span></div>
    </>}
    {budget&&('unavailable' in budget?<p className="obs-caption">预算记录暂时无法核对。</p>:
      <div role="group" aria-label="本轮预算" className="obs-budget">
        <div className="obs-input-totals">
          <span>预算占用 <b>{price('USD',budget.exposure)}</b> / {price('USD',budget.limit)}</span>
          <span>剩余 <b>{price('USD',budget.remaining)}</b></span>
        </div>
        <div className="obs-legend">
          <span>在途预留 {price('USD',budget.inFlight)}</span>
          <span>其他预留与期初差额 {price('USD',budget.unconfirmed)}</span>
          <span>占用峰值 {price('USD',budget.peak)}</span>
        </div>
        {(budget.inFlight>0||budget.unconfirmed>0)&&
          <p className="obs-caption">上方费用按用量回执计算。预算占用还包括预留，最终扣费以供应商账单为准。</p>}
      </div>)}
    {(value.unpriced>0||value.missing>0||!value.requests)&&<p className="obs-caption">
      {value.unpriced>0&&<span>{count(value.unpriced)} 笔未定价。 </span>}
      {value.missing>0&&<span>{count(value.missing)} 次请求缺少用量回执。 </span>}
      {!value.requests&&!value.missing&&'尚无可核对的用量回执。'}
    </p>}
  </div>
}

export function ChargeLine({value,label}:{value:Charge;label:string}){
  return <div className="obs-receipt" title={'输入 '+count(value.input)+'，输出 '+count(value.output)+'，缓存命中 '+ratio(value.hitRate)}>
    <span className="truncate">{label}</span><small>{count(value.requests)} 笔</small>
    <small>{count(value.tokens)} token</small><b className="obs-amount">{money(value,true)}</b>
  </div>
}

export function WorkerCharges({worker}:{worker:Assignment}){
  return <section className="obs-block">
    <h3>模型费用</h3>
    <ChargeSummary value={worker.usage} compact/>
    {worker.models.map(m=><ChargeLine key={m.model} label={m.model} value={m}/>)}
    {worker.deliveries.map(d=><details key={d.number}>
      <DisclosureSummary><ChargeLine value={d.usage} label={'第 '+d.number+' 轮交付'}/></DisclosureSummary>
      <div className="obs-inset">{d.phases.map(p=><ChargeLine key={p.name} label={phases[p.name]??p.name} value={p}/>)}
        <p className="obs-caption">命中 {count(d.usage.hit)}，未命中 {count(d.usage.miss)}，未知 {count(d.usage.unknown)}，输出 {count(d.usage.output)}</p>
      </div>
    </details>)}
    {worker.compactions>0&&<small>压缩 {worker.compactions} 次</small>}
  </section>
}

function useLedger(active:boolean,project?:string,period='all'){
  const base=project?'/projects/'+segment(project)+'/expenses':'/insights/expenses'
  return useRecordSync({path:base+'?period='+period,active,waitMs:active?5000:0,parse:raw=>{
    const data=raw as Ledger
    if(!data?.usage||data.period!==period||data.project!==(project??null))throw Error('无法核对当前账单。')
    return data
  }})
}

function Health({read}:{read:ReturnType<typeof useLedger>}){
  const data=read.value
  return <>
    {read.error&&<p role="alert">{data?'同步失败，保留上次结果。':''}{read.error}</p>}
    {read.loading&&!data&&<p role="status">正在汇总回执…</p>}
    {data&&(data.indexing||data.errors>0)&&<p className="obs-caption" role="status">
      {data.indexing?'正在索引历史，以下仅含已读记录。':data.errors+' 份历史暂时无法读取，合计可能不完整。'}</p>}
  </>
}

function Runs({project,run,open,data}:{project:HostProject;run?:string;open:(id:string)=>void;data:Ledger}){
  return <section className="obs-block">
    <h3>运行明细 <small>{data.runs.length} 次运行</small></h3>
    {data.runs.map(r=>{
      const owner=project.runs.find(x=>x.id===r.id)
      return <button key={r.id} className="obs-row obs-line" title={r.id} onClick={()=>open(r.id)} disabled={!owner}>
        <span className="obs-name"><span className="truncate">{owner?.title||r.name}</span>
          <small>{stamp(r.started_at)} · {statusName(r.status)}{r.id===run?' · 本次':''}</small></span>
        <span className="spacer"/><strong>{money(r.usage)}</strong>{owner&&<ArrowUpRight size={15}/>}
      </button>
    })}
  </section>
}

export function ProjectLedger({project,run,open,active}:{project:HostProject;run:string;open:(id:string)=>void;active:boolean}){
  const read=useLedger(active,project.id)
  const data=read.value
  return <>
    <Health read={read}/>
    {data&&<>
      <h3>项目账单 <small>{project.name}</small></h3>
      <ChargeSummary value={data.usage}/>
      <Runs project={project} data={data} open={open} run={run}/>
    </>}
  </>
}

export function ExpenseBoard({active,projects,open,close}:{
  active:boolean;projects:HostProject[];open:(run:string)=>void;close:()=>void
}){
  const [period,change]=useState('week')
  const [scope,choose]=useState<string>()
  const project=projects.find(p=>p.id===scope)
  const read=useLedger(active,project?.id,period)
  const data=read.value
  const exit=()=>scope?choose(undefined):close()
  return <section className="obs-sheet obs-board" aria-label="费用统计" onKeyDown={e=>{if(e.key==='Escape')exit()}}>
    <header className="obs-tabs">
      <button className="mod-button" onClick={exit}><ChevronLeft size={16}/>{scope?'全部项目':'返回调度'}</button>
      <div className="switcher" role="group" aria-label="统计时段">
        {([['today','今天'],['week','近 7 天'],['month','近 30 天'],['all','全部']] as const).map(([key,label])=>
          <button key={key} aria-pressed={period===key} onClick={()=>change(key)}>{label}</button>)}
      </div>
    </header>
    <div className="obs-scroll" data-scroll>
      <Health read={read}/>
      {data&&<>
        <div className="obs-line"><ReceiptText size={17}/><h3>{project?.name||'全部项目'} · 模型费用</h3></div>
        <ChargeSummary value={data.usage}/>
        <Heatmap key={period+(project?.id??'')} data={data}/>
        {!data.usage.requests&&!data.usage.missing&&!data.indexing?<p className="obs-caption">此时段没有记录，可切换到其他时段。</p>:
          <div className="obs-split">
            <div>
              {project?<Runs project={project} data={data} open={open}/>:<section className="obs-block">
                <h3>按项目</h3>
                {data.projects.map(p=>{
                  const canOpen=projects.some(item=>item.id===p.id&&!item.archived)
                  return <button key={p.id||'none'} className="obs-row obs-line" disabled={!canOpen}
                    onClick={()=>{if(p.id)choose(p.id)}}>
                    <span className="obs-name"><span className="truncate">{p.name||p.id||'未关联项目'}</span>
                      <small>{count(p.usage.tokens)} token · {ratio(p.usage.hitRate)} 命中</small></span>
                    <span className="spacer"/><strong>{money(p.usage)}</strong>{canOpen&&<ChevronRight size={14}/>}
                  </button>
                })}
              </section>}
            </div>
            <div>
              <section className="obs-block"><h3>按模型</h3>
                {data.models.map(m=><ChargeLine key={m.name} label={m.name} value={m.usage}/>)}
              </section>
              <section className="obs-block"><h3>每日用量</h3>
                {data.days.map(d=><ChargeLine key={d.date} label={d.date} value={d.usage}/>)}
              </section>
            </div>
          </div>}
      </>}
    </div>
  </section>
}
