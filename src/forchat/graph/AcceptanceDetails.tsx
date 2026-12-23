import {DisclosureSummary} from '../Disclosure'
import { string, type Instance } from './projection'
import './acceptance.css'

const stages:Record<string,string>={dispatch:'派工约定',integration:'整合增补',review:'独验范围'}
const results:Record<string,string>={passed:'报告通过',failed:'报告未通过',unverified:'未验证'}

// Only show the server's contract and the current delivery's own observations.
// The user's acceptance of a published snapshot lives in the delivery view.
export function acceptanceRows(data:unknown) {
  if(!Array.isArray(data))return []
  return data.flatMap(row=>{
    if(!row||!string(row.name)||!string(row.setup)||!string(row.expected)||!Object.hasOwn(stages,row.stage))return []
    return [{name:string(row.name),setup:string(row.setup),expected:string(row.expected),stage:stages[row.stage],
      result:Object.hasOwn(results,row.reportedStatus)?string(row.reportedStatus):'',
      image:string(row.requiredImage),observed:string(row.observation)}]
  })
}

export function AcceptanceDetails({worker}:{worker:Instance}) {
  const data=worker.raw.acceptanceCases
  if(!Array.isArray(data)||!data.length)return null
  const cases=acceptanceRows(data)
  if(cases.length!==data.length)return <small role="status">此轮验收项不完整。</small>
  return <details className="fc-acceptance" key={worker.id+'/'+worker.delivery}>
    <DisclosureSummary>验收项 <span>{cases.length}</span></DisclosureSummary>
    {cases.map((item,index)=><section key={item.name}>
      {cases[index-1]?.stage!==item.stage&&<div className="fc-case-stage">{item.stage}</div>}
      <div className="fc-case-label">
        <span aria-hidden className="fc-case-number"/>
        <b>{item.name}</b>
        <span className="fc-case-status" data-result={item.result}>{results[item.result]||'尚未回报'}</span>
      </div>
      <dl>
        <dt>操作</dt><dd>{item.setup}</dd>
        <dt>预期</dt><dd>{item.expected}</dd>
        {item.image&&<><dt>需截图</dt><dd>{item.image}</dd></>}
        {item.observed&&<><dt>回报</dt><dd>{item.observed}</dd></>}
      </dl>
    </section>)}
  </details>
}
