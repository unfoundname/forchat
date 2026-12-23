import { useState } from 'react'
import { Check, Copy, Pencil, RotateCcw, X } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { checkLimits } from './flowRules'
import type { Workflow } from './types'
import './limits.css'

type Props={flow:Workflow;save:(next:Workflow)=>void}

export function DispatchLimits({flow,save}:Props) {
  return <LimitsForm key={[flow.id,flow.maxDepth,flow.maxWorkers].join(':')} flow={flow} save={save}/>
}

function LimitsForm({flow,save}:Props) {
  const [depth,setDepth]=useState(String(flow.maxDepth??''))
  const [count,setCount]=useState(String(flow.maxWorkers??''))
  const next={...flow,maxDepth:depth?Number(depth):undefined,maxWorkers:count?Number(count):undefined}
  const error=checkLimits(next)
  const dirty=flow.maxDepth!==next.maxDepth || flow.maxWorkers!==next.maxWorkers
  function apply() {
    if (dirty && !error) save(next)
  }
  function reset() {
    setDepth(String(flow.maxDepth??''))
    setCount(String(flow.maxWorkers??''))
  }
  return <form className="wf-limits" aria-label="工作流派发上限" onContextMenu={e=>{
    const target=e.target as Element
    if(target.closest('input,textarea'))return
    const input=target.closest('label')?.querySelector('input')
    const choices:ContextAction[]=[]
    if(input) {
      const isDepth=input.name==='depth'
      const label=isDepth?'最大深度':'实例上限'
      choices.push({label:'编辑'+label,icon:Pencil,action:()=>{input.focus();input.select()}})
      if(!isDepth||!flow.edges.some(([a,b])=>a===b)) {
        choices.push({label:'清除'+label,icon:X,disabled:!input.value,
          action:()=>isDepth?setDepth(''):setCount('')})
      }
    }
    menuFor(e,[
      ...choices,
      {label:'应用上限',icon:Check,action:apply,disabled:!dirty||!!error},
      {label:'恢复已保存的上限',icon:RotateCcw,action:reset,disabled:!dirty},
      {label:'复制派发上限',icon:Copy,separator:true,
        action:()=>copyText(flow.name+'\n最大深度 '+(depth||'未设置')+'\n实例上限 '+(count||'未设置'))},
    ])
  }} onSubmit={e=>{
    e.preventDefault()
    apply()
  }}>
    <div className="wf-limit-head">
      <b className="truncate" title={flow.name}>{flow.name}的派发上限</b>
      <span className="spacer"/>
      <button type="submit" className="mod-button" disabled={!dirty||!!error}>应用上限</button>
    </div>
    <label>最大深度<input type="number" name="depth" min="1" inputMode="numeric" value={depth}
      onChange={e=>setDepth(e.target.value)} placeholder="未设置"/></label>
    <label>实例上限<input type="number" name="workers" min="1" inputMode="numeric" value={count}
      onChange={e=>setCount(e.target.value)} placeholder="未设置"/></label>
    {error ? <p role="alert">{error}</p> :
      <p>主控深度为 0，达到上限后停止向下拆分。</p>}
  </form>
}

