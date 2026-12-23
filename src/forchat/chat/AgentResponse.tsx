import {DisclosureSummary} from '../Disclosure'
import {MessageLink,MessageText} from './MessageText'
import type {Activity,SessionPlan} from './taskProtocol'
import './agentResponse.css'

const labels:Record<string,string>={read:'读取',glob:'查找文件',grep:'搜索代码',run_code:'批量查询',memory:'查阅记忆',start_work:'提交需求'}

export function AgentResponse({plan,activity=[]}:{plan?:SessionPlan;activity?:Activity[]}) {
  if(!activity.length&&!plan)return null
  const assignments=plan?.assignments??[]
  return <div className="fc-agent-result">
    {activity.length>0&&<details>
      <DisclosureSummary>执行了 {activity.length} 个步骤</DisclosureSummary>
      <ol>{activity.map(({tool,subject,ok},i)=><li key={i}>
        <span>{labels[tool]??tool}</span>
        <code>{ok&&tool==='read'&&subject!=='.'&&!subject.startsWith('attachments/')?
          <MessageLink raw={subject}>{subject}</MessageLink>:subject}</code>
        {!ok&&<span className="fc-step-issue">未成功</span>}
      </li>)}</ol>
    </details>}
    {plan&&<MessageText text={plan.summary}/>}
    {!!assignments.length&&<details>
      <DisclosureSummary>分工方案 · {assignments.length} 项</DisclosureSummary>
      <ol>{assignments.map(({template,task,acceptance},i)=><li className="fc-assignment" key={i}>
        <code className="fc-agent-template">{template}</code>
        <div><MessageText text={task}/><small>验收目标　{acceptance}</small></div>
      </li>)}</ol>
    </details>}
  </div>
}
