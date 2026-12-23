import {DisclosureSummary} from '../Disclosure'
import {useState} from 'react'
import {Pencil} from 'lucide-react'
import {errorText,post,request,segment} from '../api'
import type {Raw,HostWorkflow} from '../types'
import {object,text} from './model'

type Editor={role:string;raw:string;digest:string}
type Saved=(id:string)=>void

export function Revision({workflow,node,detail,open}:{workflow:HostWorkflow;node:string;detail:Raw;open:Saved}) {
  const [editing,edit]=useState<Editor>()
  const [pending,busy]=useState(false)
  const [error,warn]=useState('')
  const digest=text(detail.baseDigest)
  if(!workflow.raw.revisionHistory||!digest||!object(detail.raw))return null

  function begin() {
    warn('')
    edit({role:text(object(detail.effective)?.role),raw:JSON.stringify(detail.raw,null,2),digest})
  }
  async function save(){
    if(!editing||pending)return
    warn('')
    busy(true)
    try{
      const raw=object(JSON.parse(editing.raw))
      if(!raw)throw Error('节点声明应为 JSON 对象。')
      const url='/workflows/'+segment(workflow.id)+'/nodes/'+segment(node)+'/draft'
      const result=await post(url,{baseDigest:editing.digest,roleText:editing.role,raw})
      if(!text(result.id)||result.baseId!==workflow.id||result.validation!=='configuration-passed')
        throw Error('未收到当前定义的有效草稿回执。')
      edit(undefined)
      open(text(result.id))
    }catch(e){warn(errorText(e))}
    finally{busy(false)}
  }
  if(!editing)return <button className="mod-button" onClick={begin}><Pencil size={14}/>编辑节点</button>
  return <section className="fc-node-edit">
    <label>节点指令<textarea aria-label="节点指令" value={editing.role} disabled={pending}
      onChange={e=>edit({...editing,role:e.target.value})}/></label>
    <details><DisclosureSummary>节点声明</DisclosureSummary><textarea spellCheck={false} aria-label="节点声明"
      value={editing.raw} disabled={pending} onChange={e=>edit({...editing,raw:e.target.value})}/></details>
    {error&&<p role="alert">{error}</p>}
    {digest!==editing.digest&&<p role="status">原定义已变更，保留当前编辑。请核对新版后再保存。</p>}
    <div><button className="mod-button" disabled={pending||!editing.role.trim()||digest!==editing.digest}
      onClick={()=>void save()}>{pending?'正在校验…':'另存工作流草稿'}</button>
      <button className="mod-button" disabled={pending} onClick={()=>edit(undefined)}>取消</button></div>
  </section>
}

export function EnableDraft({workflow,sync}:{workflow:HostWorkflow;sync:()=>void}){
  const [pending,busy]=useState(false)
  const [error,warn]=useState('')
  if(workflow.raw.draft!==true||!workflow.raw.revisionHistory)return null
  async function change(){
    if(pending)return
    busy(true);warn('')
    try {
      const intent=workflow.enabled?'disable':'enable'
      const response=await request('/workflows/'+segment(workflow.id)+'/'+intent,{method:'POST'})
      const state=await response.json()
      if(state.id!==workflow.id||state.enabled!==!workflow.enabled)throw Error('工作流启用状态未确认。')
      sync()
    }catch(e){warn(errorText(e))}
    finally{busy(false)}
  }
  return <><button className="mod-button" disabled={pending} onClick={()=>void change()}>
    {workflow.enabled?'停用此版本':'启用此版本'}</button>{error&&<span role="alert">{error}</span>}</>
}
