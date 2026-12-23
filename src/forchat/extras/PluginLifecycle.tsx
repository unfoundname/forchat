import {useState} from 'react'
import {Play,Power} from 'lucide-react'
import {post,segment} from '../api'
import type {Raw} from '../types'
import {caption,record} from './read'

const statuses={running:'运行中',waiting:'等待依赖',error:'启动失败',stopped:'已停止',exited:'已退出'}
const actions={start:'启动',restart:'重启',stop:'停止'}
const serviceNames:Record<string,string>={model:'模型',terminal:'终端',compression:'上下文压缩',agent_loop:'Agent 执行循环',tool_pipeline:'工具管线'}
type Action=keyof typeof actions
type Status=keyof typeof statuses

function strings(list:unknown):string[]{
  return Array.isArray(list)?list.map(caption).filter(Boolean):[]
}

export function parseLifecycle(data:Raw,manifest:Raw){
  if(!data.lifecycle)return
  const info=record(data.lifecycle)
  const status=info.status as Status
  if(!Object.hasOwn(statuses,status))throw Error()
  const requires=record(manifest.requires??{})
  const injected=record(info.dependencies??{})
  const needs=Object.entries(requires).map(([key,target])=>{
    const actual=caption(injected[key])
    return caption(key)+' → '+caption(target)+(actual&&!String(target).includes(':')?' · '+actual:'')
  })
  const provides=strings(manifest.provides).map(k=>Object.hasOwn(serviceNames,k)?serviceNames[k]:k)
  const dependents=strings(info.dependents)
  const fields=[
    ['加载方式',info.embedded?'应用内置':'已安装插件'],
    ['运行状态',statuses[status]],
    ...provides.length?[['服务',provides.join('、')]]:[],
    ...needs.length?[['依赖',needs.join('、')]]:[],
    ...dependents.length?[['正在使用它',dependents.join('、')]]:[],
  ]
  return {status,fields,waiting:caption(info.waiting),dependents,granted:info.granted}
}

type Lifecycle=NonNullable<ReturnType<typeof parseLifecycle>>
export function PluginLifecycle({id,info,read}:{id:string;info:Lifecycle;read:()=>void}){
  const [pending,request]=useState<Action>()
  const [busy,setBusy]=useState(false)
  const [error,warn]=useState(false)
  async function change(action:Action){
    setBusy(true)
    warn(false)
    try{
      const data=await post('/plugins/'+segment(id)+'/'+action,{})
      if(data.id!==id||!(data[action]===true||data.status==='waiting'))throw Error()
      request(undefined)
      read()
    }catch{warn(true)}
    finally{setBusy(false)}
  }
  const active=info.status==='running'
  return <section className="host-lifecycle" aria-label="插件运行管理">
    {info.waiting&&<p>{info.waiting}</p>}
    {error&&<p role="alert">操作未完成，请检查插件依赖和权限。</p>}
    {pending?<><p>这会中断正在使用此插件的任务或终端。{info.dependents.length>0?'依赖它的插件也会暂停。':''}</p>
      <button type="button" disabled={busy} className="mod-button" onClick={()=>request(undefined)}>取消</button>
      <button type="button" disabled={busy} className="mod-button" onClick={()=>void change(pending)}>确认{actions[pending]}</button></>:<>
      <button type="button" disabled={busy} className="mod-button" onClick={()=>active?request('restart'):void change('start')}>
        <Play size={15}/>{active?'重启':'启动'}插件</button>
      {(active||info.status==='waiting')&&<button type="button" disabled={busy} className="mod-button" onClick={()=>active?request('stop'):void change('stop')}>
        <Power size={15}/>停止插件</button>}
      <small>仅影响本次运行，重启应用后按清单加载。</small>
    </>}
  </section>
}
