import {useState,type FormEvent} from 'react'
import {Play,Plus} from 'lucide-react'
import {Dialog} from '../../shared/ui'
import {errorText,post} from '../api'
import type {HostWorkflow,Raw} from '../types'
import {object,strings,text} from './model'
import {useRead} from './read'

export function CreateWorkflow({current,open}:{current:HostWorkflow;open:(id:string)=>void}) {
  const [visible,show]=useState(false)
  return <>
    <button className="mod-button" onClick={()=>show(true)}><Plus size={15}/>新建工作流</button>
    {visible&&<Draft current={current} close={()=>show(false)} open={open}/>}
  </>
}

function Draft({current,close,open}:{current:HostWorkflow;close:()=>void;open:(id:string)=>void}) {
  const [source,select]=useState('copy')
  const [name,rename]=useState('')
  const [id,setId]=useState('')
  const [description,edit]=useState('')
  const [error,warn]=useState('')
  const [pending,busy]=useState(false)
  const validId=/^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/.test(id)
  const allowed=validId&&!!name.trim()&&(source!=='copy'||!!description.trim())
  async function save(event:FormEvent) {
    event.preventDefault()
    if(!allowed||pending)return
    busy(true);warn('')
    try {
      const saved=await post('/workflows/create',{id,name:name.trim(),requirement:description.trim(),
        ...(source==='copy'?{source_id:current.id}:{preset:source})})
      if(saved.id!==id||saved.draft!==true||saved.enabled!==false)throw Error('未收到已保存的停用草稿，请核对工作流目录。')
      close()
      open(id)
    }catch(e){warn(errorText(e))}
    finally{busy(false)}
  }
  return <Dialog label="新建工作流" dismiss={close} className="fc-flow-modal">
    <form onSubmit={save}>
      <label>工作流名称<input value={name} maxLength={100} required onChange={e=>rename(e.target.value)}/></label>
      <label>工作流 ID<input value={id} placeholder="例如 team-review" maxLength={80} required
        onChange={e=>setId(e.target.value.trim())}/></label>
      {id&&!validId&&<p role="alert">用字母或数字开头，可使用英文句点、下划线与连字符。</p>}
      <label>起始定义<select aria-label="起始定义" value={source} onChange={e=>select(e.target.value)}>
        <option value="copy">从「{current.name}」派生</option>
        <option value="starter">单个 Worker</option>
        <option value="delivery">交付团队</option>
      </select></label>
      <label>入口指令<textarea maxLength={12000} required={source==='copy'} value={description}
        placeholder="补充统筹方式、交付要求和验收条件" onChange={e=>edit(e.target.value)}/></label>
      <p>新草稿默认停用，现有运行沿用启动时的工作流。</p>
      {error&&<p role="alert">{error}</p>}
      <footer><button type="button" className="mod-button" onClick={close}>取消</button>
        <button type="submit" className="mod-button" disabled={!allowed||pending}>{pending?'正在保存…':'保存草稿'}</button></footer>
    </form>
  </Dialog>
}

type Choice={name:string;task:string;worker?:string;case?:string;missing:string[]}
function options(plan:Raw) {
  const list:Choice[]=[]
  if(plan.package_ready===true)list.push({name:'整包验证',task:'依次执行工作流声明的独立案例与联合验证。',missing:[]})
  for(const row of Array.isArray(plan.workers)?plan.workers:[]) {
    const worker=object(row)
    if(!worker||!worker.standalone||!text(worker.name)||!Array.isArray(worker.cases))continue
    for(const item of worker.cases){
      const entry=object(item)
      if(!entry||!text(entry.id))continue
      list.push({name:text(worker.name)+' / '+text(entry.id),task:text(entry.task),missing:strings(worker.missing_tools),
        worker:text(worker.name),case:text(entry.id)})
    }
  }
  return list
}

export function StartEvaluation({root,workflow,jobs,done}:{
  root:string;workflow:string;jobs:Raw[];done:(id:string)=>void
}) {
  const [visible,show]=useState(false)
  const [selected,select]=useState('')
  const [baseline,compare]=useState('')
  const [error,warn]=useState('')
  const [pending,busy]=useState(false)
  const plan=useRead(root+'/validation',false)
  const list=plan.value?options(plan.value):[]
  const choice=list.find(c=>c.name===selected)??list[0]
  const mode=choice?.worker?'worker':'package'
  const related=jobs.filter(job=>job.mode===mode&&job.workflow===workflow&&
    (job.worker??undefined)===choice?.worker&&(job.case??undefined)===choice?.case&&
    !['running','interrupted','error'].includes(text(job.status)))
  const allowed=!!choice&&!choice.missing.length&&!!plan.value&&!plan.error&&!plan.loading&&
    (!baseline||related.some(job=>job.id===baseline))
  async function start(e:FormEvent) {
    e.preventDefault()
    if(pending||!allowed)return
    busy(true);warn('')
    try {
      const result=await post(root+'/evaluations',{mode,worker:choice.worker,case:choice.case,baseline:baseline||undefined})
      if(result.workflow!==workflow||result.mode!==mode||!text(result.id)||result.status!=='running'||
          (result.worker??undefined)!==choice.worker||(result.case??undefined)!==choice.case)
        throw Error('无法确认评测任务的归属，请核对运行记录。')
      show(false)
      done(text(result.id))
    }catch(reason){warn(errorText(reason))}
    finally{busy(false)}
  }
  return <>
    <button className="mod-button" title="读取可用案例时会检查插件和工具" onClick={()=>{
      show(true);select('');compare('');warn('');void plan.reload()
    }}><Play size={14}/>新建评测</button>
    {visible&&<Dialog label="新建评测" className="fc-flow-modal" dismiss={()=>show(false)}>
      <form onSubmit={start}>
        {plan.loading?<p role="status">正在检查案例与工具…</p>:plan.error?<p role="alert">{plan.error}</p>:<>
          {choice?<label>评测范围<select aria-label="评测范围" value={choice.name} onChange={e=>{select(e.target.value);compare('')}}>
            {list.map(c=><option key={c.name} value={c.name}>{c.name}</option>)}
          </select></label>:<p>当前定义没有可独立运行的案例。</p>}
          {choice?.task&&<p>{choice.task}</p>}
          {text(plan.value?.package_problem)&&<p>整包验证不可用　{text(plan.value?.package_problem)}</p>}
          {!!choice?.missing.length&&<p role="alert">缺少工具　{choice.missing.join('、')}</p>}
          {!!related.length&&<label>比较基准<select aria-label="比较基准" value={baseline} onChange={e=>compare(e.target.value)}>
            <option value="">仅运行本次评测</option>
            {related.map(job=><option key={text(job.id)} value={text(job.id)}>
              {new Date(Number(job.created_at)*1000).toLocaleString('zh-CN')} · {text(job.id)}
            </option>)}
          </select></label>}
        </>}
        {error&&<p role="alert">{error}</p>}
        {choice&&<p>启动后使用服务端配置的模型与工具，可能产生模型费用。</p>}
        <footer><button className="mod-button" type="button" onClick={()=>show(false)}>取消</button>
          <button type="submit" className="mod-button" disabled={!allowed||pending}>{pending?'正在启动…':'开始评测'}</button></footer>
      </form>
    </Dialog>}
  </>
}
