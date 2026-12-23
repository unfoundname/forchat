import {useState} from 'react'
import type {HostWorkflow,Raw} from './types'
import {DisclosureSummary} from './Disclosure'

type Kind='terminal'|'compression'
type Binding=Kind|'agent_loop'
type Option={id:string;label:string;version:string}
type Selection=Record<Kind,string>
type Rules=Partial<Record<Binding,string>>&{tool_pipeline?:string[];tools?:string[]}
type Assignments={default:Rules;templates:Record<string,Record<string,Rules>>}
type Options=Record<Kind,Option[]>&{agent_loop?:Option[];tool_pipeline?:Option[]}
export type Services={
  chosen:Selection;original:Selection;options:Options;agents?:Assignments;originalAgents?:Assignments
}

const serviceNames={terminal:'终端',compression:'上下文压缩',agent_loop:'执行循环'}
const kinds:Kind[]=['terminal','compression']

export function parseServices(data:Raw):Services|undefined{
  const chosen=data.service_providers as Selection|undefined
  const options=data.service_options as Options|undefined
  const agents=data.worker_services as Assignments|undefined
  if(!chosen&&!options&&!agents)return
  if(!chosen||!options||!kinds.every(k=>typeof chosen[k]==='string'&&Array.isArray(options[k])))
    throw Error('服务端返回的运行服务配置不完整。')
  if(agents&&(!Array.isArray(options.agent_loop)||!Array.isArray(options.tool_pipeline)||
    !agents.templates||!agents.default?.agent_loop))throw Error('Worker 服务配置不完整。')
  return {chosen,options,original:chosen,agents,originalAgents:agents}
}

export function serviceChanges(value?:Services){
  if(!value)return {}
  const changed=kinds.filter(k=>value.chosen[k]!==value.original[k])
  return {
    ...(changed.length?{service_providers:Object.fromEntries(changed.map(k=>[k,value.chosen[k]]))}:{}),
    ...(value.agents!==value.originalAgents?{worker_services:value.agents}:{}),
  }
}

function ServiceSelect({kind,value,items,choose,inherited}:{kind:Binding;value?:string;items:Option[]
  choose:(value:string)=>void;inherited?:string}){
  const label=serviceNames[kind]
  const override=inherited!==undefined
  const active=value??''
  return <label>{label}
    <select aria-label={override?'模板'+label:kind==='agent_loop'?'默认执行循环':label+'提供方'} value={active}
      onChange={e=>choose(e.target.value)}>
      {override&&<option value="">跟随默认 · {items.find(p=>p.id===inherited)?.label??inherited+'（不可用）'}</option>}
      {active&&!items.some(item=>item.id===active)&&<option disabled value={active}>{active} · 不可用</option>}
      {items.map(item=><option key={item.id} value={item.id}>{item.label} · {item.id}</option>)}
    </select>
  </label>
}

function Chain({items,chain,update,group}:{items:Option[];chain:string[];group:'默认'|'模板';update:(values:string[])=>void}){
  const available=new Map(items.map(p=>[p.id,p.label]))
  const keys=[...new Set([...chain,...available.keys()])]
  return <div className="fc-model-choices" role="group" aria-label={group+'工具管线'}>
    <span className="mod-muted">{group}工具管线</span>
    {keys.map(id=>{
      const index=chain.indexOf(id)
      const name=available.get(id)??id+' · 不可用'
      return <button type="button" key={id} aria-pressed={index>=0} aria-label={group+'使用 '+name}
        title={index>=0?'移出当前管线':'追加到管线末尾'}
        onClick={()=>update(index>=0?chain.filter(v=>v!==id):[...chain,id])}>
        {index>=0&&<b>{index+1}</b>}{name}
      </button>
    })}
  </div>
}

type Props={value:Services;update:(next:Services)=>void;workflows:HostWorkflow[];flow:string
  focus:(name:string)=>void;templates:{id:string;name:string;tools:string[]}[]}

export function ServiceSettings({value,update,workflows,flow,focus,templates}:Props){
  const {agents,chosen,options}=value
  const [picked,pick]=useState('')
  const role=templates.find(r=>r.id===picked)??templates[0]
  const current=agents?.templates[flow]?.[role?.id]??{}
  const defaults={...chosen,...agents?.default}
  const chain=options.tool_pipeline??[]
  const loop=options.agent_loop??[]
  function change(patch:Rules,global=false){
    if(!agents)return
    if(global){
      update({...value,agents:{...agents,default:{...agents.default,...patch}}})
      return
    }
    const rows={...agents.templates[flow]}
    const rules=Object.fromEntries(Object.entries({...current,...patch}).filter(([,v])=>v!==undefined&&v!==''))
    if(Object.keys(rules).length)rows[role.id]=rules
    else delete rows[role.id]
    const templates={...agents.templates}
    if(Object.keys(rows).length)templates[flow]=rows
    else delete templates[flow]
    update({...value,agents:{...agents,templates}})
  }
  const pipeline=current.tool_pipeline
  const tools=current.tools
  return <>
    <details className="fc-model-section" open>
      <DisclosureSummary>运行服务</DisclosureSummary>
      {agents&&<ServiceSelect kind="agent_loop" items={loop} value={agents.default.agent_loop}
        choose={id=>change({agent_loop:id},true)}/>}
      {kinds.map(kind=><ServiceSelect key={kind} kind={kind} items={options[kind]} value={chosen[kind]}
        choose={id=>update({...value,chosen:{...chosen,[kind]:id}})}/>)}
      {agents&&(chain.length>0||!!agents.default.tool_pipeline?.length)&&<Chain items={chain} group="默认"
        chain={agents.default.tool_pipeline??[]} update={tool_pipeline=>change({tool_pipeline},true)}/>}
      <p className="fc-managed">所选服务可接收任务、命令或对话片段。请仅选择信任的插件。</p>
    </details>
    {agents&&workflows.length>0&&<details className="fc-model-section fc-agent-bindings">
      <DisclosureSummary>Worker 执行范围</DisclosureSummary>
      <label>工作流<select aria-label="执行范围工作流" value={flow} onChange={e=>{pick('');focus(e.target.value)}}>
        {workflows.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
      </select></label>
      {role?<><label>模板<select aria-label="执行范围模板" value={role.id} onChange={e=>pick(e.target.value)}>
        {templates.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}
      </select></label>
      {(['agent_loop',...kinds] as Binding[]).map(kind=><ServiceSelect key={kind} kind={kind}
        value={current[kind]} inherited={defaults[kind]??''} items={options[kind]??[]}
        choose={id=>change({[kind]:id})}/>)}
      {(chain.length>0||pipeline!==undefined)&&<><button className="mod-button" type="button"
        aria-pressed={!!pipeline} onClick={()=>change({tool_pipeline:pipeline?undefined:[...agents.default.tool_pipeline??[]]})}>
        {pipeline?'恢复默认管线':'自定义工具管线'}</button>
        {pipeline&&<Chain items={chain} group="模板" chain={pipeline} update={tool_pipeline=>change({tool_pipeline})}/>}
      </>}
      {role.tools.includes('report')&&<><button className="mod-button" type="button" aria-pressed={!!tools}
        onClick={()=>change({tools:tools?undefined:[...role.tools]})}>{tools?'恢复模板工具':'限制可用工具'}</button>
        {tools&&<div className="fc-model-choices" role="group" aria-label="本模板可用工具">
          {role.tools.map(name=><button type="button" key={name} disabled={name==='report'}
            aria-pressed={tools.includes(name)} onClick={()=>change({tools:tools.includes(name)?
              tools.filter(n=>n!==name):[...tools,name]})}>{name}</button>)}
        </div>}
      </>}
      <p className="fc-managed">只影响此模板新启动的 Worker。工具权限不能超过模板原有范围。</p></>:
        <p className="fc-managed">该工作流暂无可配置的模板。</p>}
    </details>}
  </>
}
