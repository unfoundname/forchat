import {useState} from 'react'
import {Check,Plus} from 'lucide-react'
import type {HostWorkflow,Raw} from './types'
import {design} from './workflows/model'
import {DisclosureSummary} from './Disclosure'
import {parseServices,serviceChanges,ServiceSettings,type Services} from './ServiceSettings'
import './models.css'

export type Provider={id:string;name:string;models:string[];base_url:string;has_api_key:boolean;managed?:boolean;version?:string}
type Routes={default:string;allowed:string[];templates:Record<string,Record<string,string>>}
export type Settings={
  providers:Provider[];routes:Routes;original:Routes;configured:boolean;revision:string
  keys:Record<string,string>;changed:string[];services?:Services
}

export function parseProfiles(data:Raw):Settings|undefined{
  if(!data.worker_models)return
  const routes=data.worker_models as Routes
  if(!Array.isArray(data.chat_providers)||!data.chat_providers.length||
    !Array.isArray(routes.allowed)||!routes.allowed.includes(routes.default)||!routes.templates)
    throw Error('服务端返回的模型配置不完整。')
  return {routes,original:routes,configured:data.worker_models_configured!==false,providers:data.chat_providers as Provider[],
    revision:String(data.model_revision??''),keys:{},changed:[],services:parseServices(data)}
}

export function modelChanges(value:Settings){
  const provider_updates=value.providers.filter(p=>!p.managed&&value.changed.includes(p.id)).map(p=>({
    id:p.id,base_url:p.base_url,models:p.models,...value.keys[p.id]?.trim()?{api_key:value.keys[p.id].trim()}:{},
  }))
  return {model_revision:value.revision,
    ...(value.routes!==value.original||provider_updates.length?{worker_models:value.routes,provider_updates}:{}),
    ...serviceChanges(value.services)}
}

export function ModelSettings({value,workflows,update}:{value:Settings;workflows:HostWorkflow[];update:(next:Settings)=>void}){
  const {providers,routes,keys,services}=value
  const [picked,pick]=useState(routes.default.split(':')[0])
  const [draft,type]=useState<Record<string,string>>({})
  const [flow,focus]=useState(workflows.find(w=>w.id==='requirement-driven')?.id??workflows[0]?.id??'')
  const workflow=workflows.find(w=>w.id===flow)
  const templates=workflow?design(workflow)?.workers??[]:[]
  const current=providers.find(p=>p.id===picked)??providers[0]
  const selected=current.id
  const choices=providers.flatMap(p=>p.models.map(m=>({key:p.id+':'+m,label:p.name+' / '+m})))
  const listed=choices.filter(c=>routes.allowed.includes(c.key))
  const missing=routes.allowed.filter(key=>!listed.some(c=>c.key===key))
  const used=(key:string)=>routes.default===key||Object.values(routes.templates).some(mapping=>Object.values(mapping).includes(key))
  const input=draft[selected]?.trim()??''
  function provider(fields:Partial<Provider>,key?:string,next=routes){
    update({...value,providers:providers.map(p=>p===current?{...p,...fields}:p),routes:next,
      keys:key===undefined?keys:{...keys,[selected]:key},
      changed:[...new Set([...value.changed,selected])]})
  }
  function assign(changes:Partial<Routes>){
    update({...value,routes:{...routes,...changes}})
  }
  function changeDefault(key:string){
    const placeholder=value.original.default
    const first=providers.find(p=>p.id===placeholder.split(':')[0])
    const unused=!Object.values(routes.templates).some(mapping=>Object.values(mapping).includes(placeholder))
    const drop=!value.configured&&first&&!first.managed&&!first.has_api_key&&!keys[first.id]?.trim()&&unused&&key!==placeholder
    assign({default:key,allowed:drop?routes.allowed.filter(k=>k!==placeholder):routes.allowed})
  }
  function add(){
    if(!input||current.models.includes(input)||current.models.length>=64)return
    const route=selected+':'+input
    provider({models:[...current.models,input]},undefined,{...routes,allowed:[...routes.allowed,route]})
    type({...draft,[selected]:''})
  }
  function changeTemplate(name:string,key:string){
    const assignments={...routes.templates[flow]}
    if(key)assignments[name]=key
    else delete assignments[name]
    assign({templates:{...routes.templates,[flow]:assignments}})
  }
  const models=<>{listed.map(c=><option value={c.key} key={c.key}>{c.label}</option>)}
    {missing.map(key=><option key={key} value={key} disabled>{key} · 不可用</option>)}</>
  return <>
    <label>默认模型<select aria-label="默认模型" value={routes.default} onChange={e=>changeDefault(e.target.value)}>{models}</select></label>
    {missing.map(key=><div className="fc-unavailable" key={key}>
      <span>{key} 不可用，请启用对应插件或调整模型分配。</span>
      {!used(key)&&<button type="button" className="mod-button" onClick={()=>assign({allowed:routes.allowed.filter(k=>k!==key)})}>停止派工</button>}
    </div>)}
    <details className="fc-model-section" open>
      <DisclosureSummary>模型与供应商</DisclosureSummary>
      <label>供应商<select value={selected} onChange={e=>pick(e.target.value)}>
        {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      {current.managed?<p className="fc-managed">由插件 {current.id} {current.version} 提供，连接配置由插件管理。</p>:<>
      <label>API 地址<input aria-label="API 地址" type="url" autoComplete="off" readOnly={selected==='openai'}
        value={current.base_url} onChange={e=>provider({base_url:e.target.value,has_api_key:false},'')}/></label>
      <label>模型密钥<input type="password" autoComplete="new-password" aria-label="模型密钥"
        value={keys[selected]??''} placeholder={current.has_api_key?'已配置，留空保留原密钥':'尚未配置'}
        onChange={e=>provider({},e.target.value)}/></label>
      <div className="fc-model-add">
        <label>模型 ID<input autoComplete="off" placeholder="输入模型 ID" value={draft[selected]??''} maxLength={160}
          onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing){e.preventDefault();add()}}}
          onChange={e=>type({...draft,[selected]:e.target.value})}/></label>
        <button type="button" className="mod-button" aria-label="添加模型" onClick={add}
          disabled={!input||current.models.includes(input)||current.models.length>=64}><Plus size={16}/>添加</button>
      </div>
      </>}
      <div className="fc-model-choices" role="group" aria-label="允许派工的模型">
        <span className="mod-muted">允许派工</span>
        {current.models.map(name=>{
          const key=current.id+':'+name
          const enabled=routes.allowed.includes(key)
          return <button type="button" key={key} disabled={used(key)} aria-pressed={enabled} aria-label={'启用 '+name}
            title={used(key)?'默认或模板已使用此模型':enabled?'停止用于后续任务':'允许派工使用'}
            onClick={()=>assign({allowed:enabled?routes.allowed.filter(v=>v!==key):[...routes.allowed,key]})}>
            {enabled&&<Check size={14}/>}{name}</button>
        })}
      </div>
    </details>
    {workflows.length>0&&<details className="fc-model-section">
      <DisclosureSummary>按 Worker 模板分配</DisclosureSummary>
      <label>工作流<select aria-label="模型分配工作流" value={flow} onChange={e=>focus(e.target.value)}>
        {workflows.map(w=><option value={w.id} key={w.id}>{w.name}</option>)}</select></label>
      {templates.map(t=><label key={t.id} title={t.description}><span className="truncate">{t.name}</span>
        <select aria-label={t.id+' 的默认模型'} value={routes.templates[flow]?.[t.id]??''}
          onChange={e=>changeTemplate(t.id,e.target.value)}>
          <option value="">跟随默认模型</option>{models}
        </select></label>)}
    </details>}
    {services&&<ServiceSettings value={services} update={next=>update({...value,services:next})}
      workflows={workflows} flow={flow} focus={focus} templates={templates}/>}
  </>
}
