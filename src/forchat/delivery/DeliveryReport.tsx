import {useState} from 'react'
import {Check, CircleCheck, CircleMinus, CircleX, FileText, GitBranch, MessageSquare} from 'lucide-react'
import {DisclosureMark,DisclosureSummary} from '../Disclosure'
import {MessageText} from '../chat/MessageText'
import {acceptanceRows} from '../graph/AcceptanceDetails'
import {CheckResults} from '../graph/CheckResults'
import type {DeliveryProps,HostRun,Raw} from '../types'
import {object,ordinal,records,string,strings} from './versions'

type ReportProps=Pick<DeliveryProps,'feedback'>&{delivery:Raw;nodes:Raw[];run:HostRun}
type Case=ReturnType<typeof acceptanceRows>[number]
const checkState:Record<string,string>={
  signed:'已签收',passed:'检查通过',failed:'检查失败',invalidated:'已失效',
}

function Acceptance({items,run,feedback}:{items:Case[]}&Pick<ReportProps,'run'|'feedback'>){
  const [selected,select]=useState<string>()
  const [all,showAll]=useState(false)
  const failed=items.filter(i=>i.result==='failed')
  const passed=items.filter(i=>i.result==='passed').length
  const other=items.length-passed-failed.length
  const current=items.find(i=>i.name===selected)??failed[0]??items.find(i=>i.result!=='passed')??items[0]
  if(!current)return null
  return <section className="fd-criteria">
    <div className="fd-heading">
      <h3>验收条件 <small>{items.length}</small></h3>
      <div className="fd-counts">
        {!!passed&&<span data-result="passed">{passed} 项通过</span>}
        {!!failed.length&&<span data-result="failed">{failed.length} 项未通过</span>}
        {!!other&&<span>{other} 项待核对</span>}
      </div>
    </div>
    <div className="fd-index" role="group" aria-label="按验收条件查看" hidden={items.length>40}>
      {items.map((item,index)=><button type="button" key={item.name} data-result={item.result}
        aria-pressed={!all&&item===current} title={item.name}
        aria-label={'查看第 '+(index+1)+' 项，'+item.name}
        onClick={()=>{select(item.name);showAll(false)}}>
        <span>{index+1}</span>{item.result==='passed'?<Check size={12}/>:item.result==='failed'?<CircleX size={12}/>:null}
      </button>)}
    </div>
    {(all?items:[current]).map(item=>{
      const failed=item.result==='failed'
      const Icon=failed?CircleX:item.result==='passed'?CircleCheck:CircleMinus
      const status=failed?'未通过':item.result==='passed'?'已通过':item.result==='unverified'?'未验证':'尚未回报'
      return <article className="fd-condition" key={item.name} data-result={item.result}>
        <div className="fd-condition-title">
          <Icon aria-label={status} size={17}/><strong>{item.name}</strong>
        </div>
        <div className="fd-case-body">
          {item.observed&&<div className="fd-observed">{item.observed}</div>}
          <details>
            <DisclosureSummary>操作与预期</DisclosureSummary>
            <dl><dt>操作</dt><dd>{item.setup}</dd><dt>预期</dt><dd>{item.expected}</dd>
              {item.image&&<><dt>截图</dt><dd>{item.image}</dd></>}
            </dl>
          </details>
          {failed&&<button className="fd-inline" onClick={()=>feedback(run.id,item.name+'\n'+item.observed)}>
            <MessageSquare size={14}/>就此项提出修改
          </button>}
        </div>
      </article>
    })}
    {items.length>1&&<button className="fd-inline fd-expand" aria-expanded={all} onClick={()=>showAll(!all)}>
      <DisclosureMark/>{all?'只看当前项':'查看全部验收条件'}
    </button>}
  </section>
}

function CheckEntry({item,nodes}:{item:Raw;nodes:Raw[]}) {
  const worker=string(item.worker)
  const name=string(nodes.find(n=>n.id===worker)?.name)
  const state=string(item.status)
  const names=strings(item.names)
  const files=Object.entries(object(item.files)?item.files:{})
  const baseline=string(item.baseline)
  const details=records(item.items)
  const full=string(item.detail)
  const problems=strings(item.unresolved)
  const [expanded,expand]=useState(state==='failed')
  return <details className="fd-receipt" data-status={state} open={expanded}
    onToggle={e=>expand(e.currentTarget.open)}>
    <DisclosureSummary title={worker}>
      <span className="truncate">{name||worker||'未记录负责人'}</span>
      {name&&worker&&<small>{worker}</small>}
      {ordinal(item.number)&&<small>第 {ordinal(item.number)} 轮</small>}
      <b>{Object.hasOwn(checkState,state)?checkState[state]:state||'状态未知'}</b>
    </DisclosureSummary>
    <div className="fd-check-body">
      {state==='invalidated'&&<p>这份检查记录已失效，需重新核对当前交付。</p>}
      <CheckResults checks={details}/>
      {!details.length&&names.map((label,index)=><p key={index}>{label}</p>)}
      {(!!problems.length||!!full)&&<details className="fd-check-reason">
        <DisclosureSummary>{problems.length?'Worker 说明':'检查原文'}</DisclosureSummary>
        {problems.map((note,i)=><p key={i}>{note}</p>)}
        {full&&<p>{full}</p>}
      </details>}
      {!files.length&&baseline&&<p>检查基准　{baseline}</p>}
      {!!files.length&&<details>
        <DisclosureSummary>核对文件 {files.length}</DisclosureSummary>
        {baseline&&<p>检查基准　{baseline}</p>}
        {files.map(([path,digest])=><p key={path}>{path}　<small>{string(digest)}</small></p>)}
      </details>}
      {!details.length&&!names.length&&!files.length&&!baseline&&!full&&!problems.length&&state!=='invalidated'&&
        <p className="fd-hint">本轮没有附加明细。</p>}
    </div>
  </details>
}

function EvidenceChecks({delivery,nodes}:Pick<ReportProps,'delivery'|'nodes'>) {
  const checks=records(delivery.checks)
  const handoffs=records(delivery.handoffs)
  const manifests=records(delivery.manifests)
  const attention=(r:Raw)=>r.status==='failed'||r.status==='invalidated'
  const issues=checks.filter(attention)
  const rest=checks.filter(c=>!attention(c))
  const signed=checks.filter(c=>c.status==='signed').length
  const passed=checks.filter(c=>c.status==='passed').length
  const failed=issues.filter(c=>c.status==='failed').length
  const entry=(item:Raw,i:number)=><CheckEntry key={JSON.stringify([item.worker,item.number,item.at,i])}
    item={item} nodes={nodes}/>
  return <section className="fd-checks">
    <div className="fd-heading">
      <h3>检查记录 <small>{checks.length}</small></h3>
      <div className="fd-counts">
        {!!signed&&<span>{signed} 份已签收</span>}
        {!!passed&&<span>{passed} 份通过未签收</span>}
        {!!failed&&<span data-result="failed">{failed} 项检查未通过</span>}
        {issues.length>failed&&<span>{issues.length-failed} 项已失效</span>}
      </div>
    </div>
    {!checks.length&&<p className="fd-hint">此轮尚无检查记录。</p>}
    {issues.map(entry)}
    {rest.length>3?<details className="fd-group"><DisclosureSummary>
        {issues.length?'其余检查':'查看检查明细'} <small>{rest.length}</small>
      </DisclosureSummary>{rest.map(entry)}</details>:rest.map(entry)}
    {!!handoffs.length&&<h3>交接核对 <small>{handoffs.length}</small></h3>}
    {handoffs.map((item,i)=><div key={i} className="fd-handoff">
      <GitBranch size={14}/><span>{string(item.from)} 交给 {string(item.to)}
        {ordinal(item.number)&&<small>　第 {ordinal(item.number)} 轮</small>}</span>
      <b data-result={item.matched===false?'failed':undefined}>{item.matched===true?'一致':item.matched===false?'不一致':'未核对'}</b>
    </div>)}
    {!!manifests.length&&<h3>交付清单 <small>{manifests.length}</small></h3>}
    {manifests.map((item,i)=><p key={i}>{string(item.path)}　<small>{string(item.worker)}</small></p>)}
  </section>
}

function Notes({items}:{items:string[]}) {
  return <div className="fd-notes">{items.map((note,i)=>{
    const parts=note.match(/^([^\n：]{2,34})：([\s\S]+)$/u)
    const lines=parts?parts[2].split('；').filter(Boolean):[note]
    if(!parts&&note.length<=94)return <p key={i}>{note}</p>
    return <details key={i}>
      <DisclosureSummary><span className="truncate">{parts?.[1]||note}</span></DisclosureSummary>
      <ul>{lines.map((text,j)=><li key={j}><MessageText text={text}/></li>)}</ul>
    </details>
  })}</div>
}

export function DeliveryReport({delivery,nodes,run,feedback}:ReportProps){
  const worker=nodes.find(item=>item.id===delivery.root)
  const items=acceptanceRows(worker?.acceptanceCases)
  const [open,expand]=useState(false)
  const summary=string(delivery.summary)
  const outstanding=strings(delivery.unresolved)
  const evidence=strings(delivery.evidence)
  const decisions=strings(delivery.decisions)
  const long=summary.length>240||summary.split('\n').length>4
  const narrative=<section className="fd-narrative">
    <div className="fd-heading"><h3>主控报告</h3>
      {long&&<button className="fd-inline" aria-expanded={open} onClick={()=>expand(!open)}>
        <FileText size={14}/>{open?'收起主控原文':'展开主控原文'}
      </button>}
    </div>
    {summary&&<div className="fd-summary" data-condensed={long&&!open}>
      {long&&!open?summary:<MessageText text={summary}/>}
    </div>}
    {!!decisions.length&&<details className="fd-group"><DisclosureSummary>主控判断 <small>{decisions.length}</small></DisclosureSummary>
      <Notes items={decisions}/></details>}
    {!!evidence.length&&<details className="fd-group"><DisclosureSummary>验证依据 <small>{evidence.length}</small></DisclosureSummary>
      <Notes items={evidence}/></details>}
  </section>
  return <>
    {!items.length&&(summary||decisions.length>0||evidence.length>0)&&narrative}
    <Acceptance items={items} run={run} feedback={feedback}/>
    <EvidenceChecks delivery={delivery} nodes={nodes}/>
    {!!outstanding.length&&<section>
      <div className="fd-heading"><h3>待处理事项 <small>{outstanding.length}</small></h3></div>
      <Notes items={outstanding}/>
    </section>}
    {!!items.length&&!!(summary||decisions.length||evidence.length)&&narrative}
  </>
}
