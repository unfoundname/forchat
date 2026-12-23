import { useState } from 'react'
import { instanceState } from '../data/runs'
import { ArrowLeftRight, CalendarDays, Check, ChevronDown, ChevronRight, Download, FileSearch, GitCompare, Plus, Search, X } from 'lucide-react'
import { VersionComparison } from './VersionComparison'
import { VersionRuns, runLabel, runTime, runStatus } from './versionRuns'
import { MetricTable } from './MetricTable'
import type { StudioHeader } from '../studio/FlowStudio'
import type { Comparison as CompareKind } from '../workspace/tools'
import type { Workflow } from '../studio/types'
import type { Catalog } from '../studio/catalog'
import type { ConversationStore } from '../session/model'
import type { Monitor } from '../dispatch/model'
import { clock } from '../dispatch/model'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { usePreference } from '../shared/preferences'
import { Workspace } from '../workspace/Workspace'
import { batches, summarize, metrics, type Metric } from './statistics'
import { Trend } from './Trend'
import { Clipboard, ClipboardList, MessageSquare, Network, TrendingUp } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import './compare.css'

type Kind='flow'|'worker'|'run'
type Item={key:string; title:string; id:string; sample?:number; subtitle?:string}
type MetricSpec={label:string;unit:string;places:number;definition:string}
const specs:Record<Metric,MetricSpec>={
  duration:{label:'平均耗时',unit:'秒',places:1,definition:'总执行时间除以样本数'},
  success:{label:'成功率',unit:'%',places:2,definition:'成功次数占全部执行次数的比例'},
  failure:{label:'失败率',unit:'%',places:2,definition:'失败次数占全部执行次数的比例'},
  misroute:{label:'工作流误选率',unit:'%',places:2,definition:'工作流选择与实际需求不符的执行占比'},
  focus:{label:'工具垂直度',unit:'%',places:2,definition:'与任务相关的工具调用占全部工具调用的比例'},
  retry:{label:'平均重试',unit:'次',places:2,definition:'重试次数除以样本数'},
  tokens:{label:'平均 Token 消耗',unit:'Token',places:0,definition:'总 Token 消耗除以样本数'},
  human:{label:'平均人工介入',unit:'次',places:2,definition:'人工介入次数除以样本数'},
}
const keys=Object.keys(specs) as Metric[]
const kinds={flow:'工作流版本',diff:'版本差异',worker:'Worker',run:'运行实例'}
const number=(n:number,d=0)=>n.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d})
const show=(n:number,key:Metric)=>number(n,specs[key].places)+(specs[key].unit==='%'?'%':' '+specs[key].unit)
function delta(value:number,base:number,key:Metric) {
  if (!base && specs[key].unit!=='%') return value?'无基准值':'持平'
  const pct=specs[key].unit==='%'
  const n=pct ? value-base : 100*(value-base)/base
  if (Math.abs(n)<.005) return '持平'
  return (n>0?'+':'') + number(n,pct?2:1) + (pct?' 个百分点':'%')
}

export function Compare({catalog,store,monitor,track,flow,heading,kind,mode}:{
  catalog:Catalog;store:ConversationStore;monitor:Monitor;track:Monitor['select'];flow:Workflow;heading:StudioHeader
  kind:CompareKind;mode:(kind:CompareKind)=>void
}) {
  const scope='compare.'+flow.id
  const [period,setPeriod]=usePreference('compare.period',14)
  const [metric,setMetric]=usePreference<Metric>('compare.metric','duration')
  const [selections,save]=usePreference<Partial<Record<Kind,string[]>>>(scope+'.selected',{})
  const [picker,open]=useState<number>()
  const [query,filter]=useState('')
  const [details,inspect]=useState<string>()
  const [deltas,enable]=useState(true)
  const versions=catalog.versions[flow.id]
  const latest=versions.at(-1)!
  const records=store.records.filter(r=>r.workflowId===flow.id)
  const hasLocal=records.some(r=>r.workflowVersion===latest.version)
  const tabs=<div className="switcher" role="group" aria-label="比较内容">
    {(Object.keys(kinds) as CompareKind[]).map(k=><button key={k}
      aria-pressed={kind===k} onClick={()=>{mode(k);inspect(undefined)}}>{kinds[k]}</button>)}
  </div>
  if (kind==='diff') return <VersionComparison versions={versions} runs={records} track={track} key={latest.version}
    tabs={tabs} heading={heading} showStats={(a,b)=>{
      save(prev=>({...prev,flow:[a,b].map(s=>flow.id+'-'+s.sample)}))
      mode('flow')
    }}/>
  const history=kind!=='run'
  // Only snapshots tagged with an existing dataset participate in statistics.
  const snapshots=[flow,...catalog.flows.filter(f=>f.id!==flow.id)].flatMap(f=>catalog.versions[f.id])
  const workers=catalog.workers.filter(w=>flow.members.includes(w.id))
  const sampledWorkers = new Set(versions.filter(s=>s.sample).flatMap(s=>s.workers.map(w=>JSON.stringify(w))))
  const choices:Item[]=kind==='flow'?snapshots.flatMap(s=>s.sample?[{
    key:s.flow.id+'-'+s.sample,id:s.flow.id,sample:s.sample,title:s.flow.name+' v'+s.version,
  }]:[])
    : kind==='worker'?workers.filter(w=>sampledWorkers.has(JSON.stringify(w)))
      .map(w=>({key:w.id,id:w.id,title:w.name,sample:2}))
    : records.map(r=>({key:r.id,id:r.id,title:r.title,subtitle:runLabel(r)}))
  const unsampled=kind==='flow'?snapshots.filter(s=>!s.sample).map(s=>s.flow.name+' v'+s.version)
    : kind==='worker'?workers.filter(w=>!sampledWorkers.has(JSON.stringify(w))).map(w=>w.name):[]
  const prior=(selections[kind]??[]).map(key=>choices.find(o=>o.key===key)).filter((it):it is Item=>!!it)
  const chosen=prior.length ? prior : choices.filter(c=>kind!=='flow'||c.id===flow.id).slice(0,3)
  const summary=(history?chosen:[]).flatMap(item=>{
    if (!item.sample) return []
    const days=batches(kind+'-'+item.id,item.sample).slice(-period)
    const total=summarize(days)
    return [{...item,days,total,values:metrics(total)}]
  })
  const dates=Array.from({length:period},(_,i)=>{
    const d=new Date()
    d.setDate(d.getDate()-period+i+1)
    return (d.getMonth()+1)+'/'+d.getDate()
  })
  const runs=chosen.map(c=>store.records.find(r=>r.id===c.id)!).filter(Boolean)
  const current=summary.find(item=>item.key===details)
  const spec=specs[metric]
  const series=summary.map(s=>({name:s.title,values:s.days.map(day=>metrics(day)[metric])}))
  function setItems(items:Item[]) {
    save(old=>({...old,[kind]:items.map(i=>i.key)})); inspect(undefined)
  }
  function pick(i:number) {filter('');open(i)}
  function choose(next:Item) {
    if(picker===undefined)return
    const items=chosen.slice()
    items[picker]=next
    setItems(items);open(undefined)
  }
  const matches=(label:string)=>label.toLowerCase().includes(query.trim().toLowerCase())
  const matched=choices.filter(c=>matches(c.title+' '+(c.subtitle??'')))
  const missing=unsampled.filter(matches)
  function exportCSV() {
    const rows=history?[
      ['模拟统计批次','日期','样本数','失败次数',...keys.map(key=>specs[key].label+' ('+specs[key].unit+')')],
      ...summary.flatMap(s=>s.days.map((day,i)=>[s.title,dates[i],day.count,day.failures,...keys.map(k=>metrics(day)[k].toFixed(specs[k].places))]))
    ]:[
      ['运行任务','项目','运行 ID','工作流 ID','运行时名称','工作流版本','提交时间','状态','耗时（秒）','Worker 数'],
      ...runs.map(r=>[r.title,r.project,r.id,r.workflowId,r.workflow,r.workflowVersion??'未记录版本',
        r.submittedAt?new Date(r.submittedAt).toISOString():runTime(r),runStatus(r),r.elapsed,r.workers.length]),
    ]
    const csv=rows.map(row=>row.map(value=>{
      const clean=String(value).replace(/^[\s]*[=+@-]/,"'$&").replaceAll('"','""')
      return '"'+clean+'"'
    }).join(',')).join('\r\n')
    const url=URL.createObjectURL(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}))
    const a=document.createElement('a')
    a.href=url;a.download=flow.name+'-'+kinds[kind]+'-对比.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),2000)
  }
  const csvAction:ContextAction={label:'导出 CSV',icon:Download,action:exportCSV}
  function actionsFor(s:Item,i:number):ContextAction[] {
    const run=kind==='run'?runs[i]:undefined
    return [
      ...(run?[
        {label:'查看运行拓扑',icon:Network,action:()=>track(run)},
        {label:'打开关联会话',icon:MessageSquare,action:()=>monitor.discuss(run)},
        {label:'复制运行 ID',icon:Clipboard,action:()=>copyText(run.id)},
      ]:[
        {label:'查看每日样本',icon:FileSearch,action:()=>inspect(s.key)},
        {label:'设为基准',icon:Check,disabled:i===0,action:()=>setItems([s,...chosen.filter(t=>t.key!==s.key)])},
        {label:'查看当前配置',icon:GitCompare,action:()=>monitor.openTool(kind==='worker'?'workers':'workflows',s.id)},
      ]),
      {label:'更换对比对象',icon:ArrowLeftRight,separator:true,action:()=>pick(i)},
      {label:'复制对象名称',icon:Clipboard,action:()=>copyText(s.title)},
      {label:'移除对比对象',icon:X,disabled:chosen.length<=1,action:()=>setItems(chosen.filter(t=>t.key!==s.key))},
    ]
  }
  function metricActions(k:Metric,i?:number):ContextAction[] {
    const line=[specs[k].label,...summary.map(s=>s.title+' '+show(s.values[k],k))].join('\t')
    return [
      {label:'在趋势图中查看',icon:TrendingUp,action:()=>{
        setMetric(k)
        document.querySelector('.cmp-plot')?.scrollIntoView({block:'nearest'})
      }},
      {label:'查看每日样本',icon:FileSearch,action:()=>{setMetric(k);inspect(summary[i??0].key)}},
      ...(i===undefined?[]:[
        {label:'复制指标值',icon:Clipboard,action:()=>copyText(show(summary[i].values[k],k))},
        {label:'设为基准',icon:Check,disabled:i===0,action:()=>setItems([chosen[i],...chosen.filter((_,j)=>j!==i)])},
      ]),
      {label:'复制本行数据',icon:ClipboardList,action:()=>copyText(line)},
      csvAction,
    ]
  }
  const header=<>
    {heading(<>
      {history && <Menu label="统计时段" className="mod-button" choices={[7,14,30].map(n=>({
        label:'近 '+n+' 天',selected:n===period,action:()=>setPeriod(n),
      }))}><CalendarDays size={15}/>近 {period} 天<ChevronDown size={14}/></Menu>}
      <IconButton icon={Download} label="导出 CSV" disabled={!chosen.length} onClick={exportCSV}/>
    </>)}
    <div className="mod-rail cmp-rail">
      {tabs}
      <span className="spacer"/>
      <button className="mod-button" aria-label="添加对比" disabled={chosen.length>=Math.min(4,choices.length)} onClick={()=>pick(chosen.length)}><Plus size={15}/><span>添加对比</span></button>
    </div>
  </>
  const pickerDialog=picker!==undefined && <Dialog label={picker===chosen.length?'添加对比':'更换对比对象'} dismiss={()=>open(undefined)}>
    <label className="mod-search"><Search size={16}/><input aria-label="搜索对比对象" value={query} onChange={e=>filter(e.target.value)} placeholder={'搜索'+kinds[kind]}/></label>
    <div className="cmp-choices">
      {matched.map(c=><button className="mod-row" key={c.key} disabled={chosen.some(t=>t.key===c.key)} onClick={()=>choose(c)}>
        <span className="mod-row-copy"><span className="truncate">{c.title}</span>
          {c.subtitle && <small>{c.subtitle}</small>}
        </span>
        {chosen.some(t=>t.key===c.key)?<Check size={15}/>:<Plus size={15}/>}
      </button>)}
      {missing.map((name,i)=><button className="mod-row" key={i} disabled>
        <span className="truncate">{name}</span><span className="spacer"/>暂无样本
      </button>)}
      {!matched.length && !missing.length && <p className="mod-empty">没有匹配项</p>}
    </div>
  </Dialog>
  const content=!chosen.length ? <div className="mod-empty">
    {kind==='run'?'当前工作流还没有运行记录':kind==='flow'?'当前工作流还没有版本样本':'当前工作流的 Worker 暂无统计样本'}
    {kind==='flow' && hasLocal && <p className="cmp-local-context">
      <VersionRuns runs={records} version={latest.version} track={track}/>，未计入评测统计。
    </p>}
    {kind==='flow' && <button className="mod-button cmp-open-versions" onClick={()=>mode('diff')}>
      查看版本差异<ChevronRight size={14}/></button>}
  </div> : <div className="mod-body cmp-body">
    {kind==='flow'&&!latest.sample && <div className="cmp-no-data">
      {hasLocal ? <span>v{latest.version} 有 <VersionRuns runs={records} version={latest.version} track={track}/>，暂无评测样本。下方展示历史版本。</span>
        : <span>当前版本 v{latest.version} 暂无样本，以下只展示有统计记录的版本。</span>}
      <button className="mod-button" onClick={()=>mode('diff')}>查看配置差异<ChevronRight size={14}/></button>
    </div>}
    {kind==='worker'&&unsampled.length>0 && <p className="cmp-no-data">
      {unsampled.join('、')} 的当前配置暂无样本。
    </p>}
    <div className="cmp-legend">
      {chosen.map((s,i)=><div className={'cmp-item cmp-'+i} key={s.key} onContextMenu={e=>menuFor(e,actionsFor(s,i))}>
        <button className="cmp-object" title={s.subtitle??'更换'+s.title} onClick={()=>pick(i)}>
          <i/><span className="truncate">{s.title}</span>
          {s.subtitle && <small>{runs[i]?.workflowVersion?'v'+runs[i].workflowVersion:'未记录版本'}</small>}
          <ChevronDown size={13}/>
        </button>
        {chosen.length>1 && <IconButton label={'移除'+s.title} icon={X} size={13} onClick={()=>setItems(chosen.filter(t=>t!==s))}/>}
      </div>)}
    </div>
    {history && <>
      <div className="cmp-heading">
        <Menu className="mod-button cmp-metric" label="趋势指标" align="left" choices={keys.map(k=>({
          label:specs[k].label,selected:metric===k,action:()=>setMetric(k),
        }))}>{spec.label}<ChevronDown size={15}/></Menu>
        <span className="spacer"/><span className="mod-muted">模拟样本</span>
        <IconButton label="查看每日样本" icon={FileSearch} onClick={()=>inspect(summary[0].key)}/>
      </div>
      <p className="mod-muted cmp-scope-note">近 {period} 天的示例数据用于演示指标对比。模型、用例和运行条件未核实，不代表实际提升。</p>
      <div className="cmp-plot"><Trend actions={[
        {label:'查看每日样本',icon:FileSearch,action:()=>inspect(summary[0].key)},
        {label:deltas?'隐藏差值':'显示差值',icon:ArrowLeftRight,disabled:summary.length<2,action:()=>enable(!deltas)},
        {label:'添加对比',icon:Plus,disabled:chosen.length>=Math.min(4,choices.length),action:()=>pick(chosen.length)},
        csvAction,
      ]} series={series} labels={dates} unit={spec.unit} percent={spec.unit==='%'} format={n=>show(n,metric)}/></div>
      <div className="cmp-heading">
        <h2>指标明细</h2><span className="spacer"/>
        {chosen.length>1 && <button className="mod-button" aria-pressed={deltas} onClick={()=>enable(!deltas)}>
          <ArrowLeftRight size={15}/>{deltas?'隐藏差值':'显示差值'}
        </button>}
      </div>
      <MetricTable columns={summary.length}>
        <table><thead><tr><th>指标</th>
          {summary.map((s,i)=><th key={s.key} onContextMenu={e=>menuFor(e,actionsFor(s,i))}>
            <button onClick={()=>inspect(s.key)} title="查看样本明细">{s.title}<ChevronRight size={13}/></button>
            {chosen.length>1 && <button className="cmp-base" aria-pressed={!i}
              onClick={()=>setItems([s,...summary.filter(o=>o!==s)])}>{!i?'基准':'设为基准'}</button>}
          </th>)}
        </tr></thead>
        <tbody>{keys.map(k=><tr key={k} data-current={k===metric} onContextMenu={e=>menuFor(e,metricActions(k))}>
          <th><button onClick={()=>setMetric(k)} title={specs[k].definition}>{specs[k].label}</button></th>
          {summary.map((s,i)=><td key={s.key} onContextMenu={e=>menuFor(e,metricActions(k,i))}>{show(s.values[k],k)}
            {!!i && deltas && <small>{delta(s.values[k],summary[0].values[k],k)}</small>}</td>)}
        </tr>)}
        <tr><th>样本数</th>{summary.map(s=><td key={s.key}>{number(s.total.count)}</td>)}</tr>
        <tr><th>失败次数</th>{summary.map(s=><td key={s.key}>{number(s.total.failures)}</td>)}</tr>
        </tbody></table>
      </MetricTable>
    </>}
    {!history && <div className="cmp-runs">
      <h2>实际派发</h2>
      <p className="mod-muted">按实例状态列出本地运行，时长取自当前采样。预演不计入真实评测，也不替代正式验收。</p>
      {runs.map((r,i)=>{
        const states = r.workers.map(w=>instanceState(r,w))
        const parts=[['done','已完成'],['running','运行中'],['waiting','等待中'],['queued','排队中'],
          ['paused','已暂停'],['failed','未通过'],['stopped','已停止']].map(([state,label])=>({
          state,label,count:states.filter(value=>value===state).length,
        })).filter(part=>part.count)
        return <button className="cmp-run" key={r.id} onClick={()=>track(r)} onContextMenu={e=>menuFor(e,actionsFor(chosen[i],i))}>
          <span className="cmp-heading"><GitCompare size={16}/><strong className="truncate">{r.title}</strong><span className="spacer"/>{clock(r.elapsed)}<ChevronRight size={14}/></span>
          <span className="cmp-run-meta">{runStatus(r)}　{runLabel(r)}</span>
          <span className="cmp-track" style={{width:r.workers.length/Math.max(1,...runs.map(t=>t.workers.length))*100+'%'}}>
            {parts.map(p=><i key={p.label} data-state={p.state} style={{flex:p.count}}/>)}
          </span>
          <span className="cmp-nums">{r.workers.length} 个 Worker {parts.map(p=><small key={p.label}>{p.label} {p.count}</small>)}</span>
        </button>
      })}
    </div>}
  </div>
  const side=current && <section className="mod-side">
    <header className="mod-title"><h2 className="truncate">{current.title}</h2><span className="spacer"/><IconButton icon={X} label="关闭样本" onClick={()=>inspect(undefined)}/></header>
    <div className="mod-scroll cmp-side">
      <p>{spec.label}按{spec.definition}计算。</p>
      <p>近 {period} 天有 {number(current.total.count)} 个模拟样本，其中 {current.total.failures} 次失败。</p>
      <button className="mod-button" onClick={()=>monitor.openTool(kind==='worker'?'workers':'workflows',current.id)}>查看当前配置<ChevronRight size={15}/></button>
      <div className="cmp-daily mod-muted"><span>日期</span><span>样本</span><span>失败</span><span>{spec.label}</span></div>
      {current.days.map((d,i)=><div className="cmp-daily" key={i} onContextMenu={e=>menuFor(e,[
        {label:'复制当日记录',icon:ClipboardList,action:()=>copyText([current.title,dates[i],d.count,d.failures,spec.label,show(metrics(d)[metric],metric)].join('\t'))},
        {label:'复制指标值',icon:Clipboard,action:()=>copyText(show(metrics(d)[metric],metric))},csvAction,
      ])}><span>{dates[i]}</span><span>{d.count}</span><span>{d.failures}</span><span>{show(metrics(d)[metric],metric)}</span></div>)}
    </div>
  </section>
  return <><Workspace header={header} panels={[{id:'analysis',content}]} companion={side}/>{pickerDialog}</>
}

