import {useRef,useState} from 'react'
import {CircleHelp,FileUp,Pencil,Plus,Trash2} from 'lucide-react'
import {Dialog,IconButton} from '../../shared/ui'
import {ApiError,post,segment} from '../api'
import {caption} from './read'

type Loading='startup'|'on_demand'
type Inputs={title:string;text:string;loading:Loading}
export type Entry=Inputs&{id:string;updatedAt?:number;time:string;masked:boolean}
export type Preview={ids:string[];deferred:number;omitted:number;budget:number}
type Action={kind:'editor';inputs:Inputs;source?:Entry}|{kind:'delete';source:Entry}|{kind:'loading'}
interface Options {
  scope:string
  current?:{id:string;name:string}
  active?:Entry
  preview?:Preview
  loaded:Entry[]
  enabled?:boolean
  sync:(openId?:string)=>void
}

function message(error:unknown) {
  if(error instanceof ApiError&&error.status===404)return '条目或项目已被移除，请先核对当前范围。'
  if(error instanceof ApiError&&[0,400,409,503].includes(error.status))return caption(error.message)
  return '服务未确认操作结果，请核对后再试。'
}

export function useKnowledgeActions({scope,current,active,preview,loaded,enabled,sync}:Options) {
  const [action,show]=useState<Action>()
  const [problem,warn]=useState('')
  const [reading,read]=useState(false)
  const [busy,wait]=useState(false)
  const file=useRef<HTMLInputElement>(null)
  const pending=useRef(false)
  const here=useRef(scope)
  here.current=scope
  const personal=scope==='personal'
  const source=action&&action.kind!=='loading'?action.source:undefined
  const newer=source&&active?.id===source.id&&active.updatedAt!==source.updatedAt?active:undefined
  function start(next?:Action) {
    if(pending.current)return
    warn('');show(next)
  }
  async function importText(source:File) {
    read(true);warn('')
    try {
      if(!/\.(md|markdown|txt)$/i.test(source.name))throw Error('请选择 UTF-8 编码的 Markdown 或 TXT 文件。')
      if(source.size>32003)throw Error('文件超过 8000 字，请分成几条知识后导入。')
      let text=''
      try {text=new TextDecoder('utf-8',{fatal:true}).decode(await source.arrayBuffer())}
      catch {throw Error('文件读取失败，请确认它是 UTF-8 文本。')}
      if(!text.trim()||text.includes('\0'))throw Error('文件内容为空或含有非文本数据。')
      if(Array.from(text).length>8000)throw Error('文件超过 8000 字，请分成几条知识后导入。')
      const title=Array.from(source.name.replace(/\.[^.]+$/,'')).slice(0,120).join('')
      if(caption(text)!==text||caption(title)!==title)throw Error('文件可能含有凭据，请先移除敏感内容。')
      if(here.current===scope)start({kind:'editor',inputs:{title,text,loading:'on_demand'}})
    } catch(error) {
      if(here.current===scope)warn(error instanceof Error?error.message:'无法读取文件。')
    } finally {read(false)}
  }
  async function save() {
    if(!action||pending.current||!current||newer)return
    pending.current=true;wait(true);warn('')
    try {
      if(action.kind==='loading'){
        if(typeof enabled!=='boolean')return
        const result=await post('/memory',{enabled:!enabled})
        if(result.enabled!==!enabled)throw Error()
        sync()
        return
      }
      const url='/memory/'+segment(scope)
      const version=action.source?{id:action.source.id,expectedUpdatedAt:action.source.updatedAt}:{}
      if(action.kind==='delete'){
        const result=await post(url+'/forget',version)
        if(typeof result.forgotten!=='boolean')throw Error()
        sync()
      }else{
        const result=await post(url,{...action.inputs,title:action.inputs.title.trim(),...version})
        if(typeof result.id!=='string'||!result.id||(action.source&&result.id!==action.source.id))throw Error()
        sync(result.id)
      }
      show(undefined)
    } catch(error) {
      warn(message(error))
      if(error instanceof ApiError&&[409,404].includes(error.status))sync()
    } finally {pending.current=false;wait(false)}
  }
  const inputs=action?.kind==='editor'?action.inputs:undefined
  const count=Array.from(inputs?.text??'').length
  const valid=inputs&&inputs.title.trim()&&Array.from(inputs.title.trim()).length<=120&&inputs.text.trim()&&count<=8000
  const heading=action?.kind==='editor'?(action.source?'编辑知识':'新建知识'):action?.kind==='delete'?'删除知识':'如何加载'
  const error=problem&&<p role="alert" className="knowledge-error">{problem}</p>
  const dialog=action&&<Dialog label={heading} className="memory-dialog" dismiss={()=>start()}>
    <form className="mod-form memory-form knowledge-edit" onSubmit={e=>{e.preventDefault();void save()}}>
      <div className="knowledge-scope"><b className="truncate">{current?.name??'正在核对范围'}</b>
        <span>{personal?'个人 Dot':'项目会话和 V5 Worker'}</span></div>
      {action.kind==='loading'?<>
        <div className="knowledge-switch">所有范围
          <button type="button" className="mod-button" role="switch" aria-label="启用知识库"
            aria-checked={enabled===true} disabled={busy||enabled===undefined||!current} onClick={save}>
            <i/>{enabled===undefined?'正在核对':enabled?'已启用':'已暂停'}
          </button>
        </div>
        <p><b>启动加载</b>{personal?'个人 Dot 在对话时读取个人偏好。':'项目会话可读取本项目资料。新任务把选中的条目发给主控、实现和独验，运行中沿用启动时的版本。'}
          {enabled&&preview&&<>下次带入 {preview.ids.length} 条。优先加载最近更新的完整条目，最多 {preview.budget} 个字符。
            {!!preview.deferred&&<>另有 {preview.deferred} 条转为按需读取。</>}</>}</p>
        {enabled&&preview&&loaded.length>0&&<div className="knowledge-loaded">
          {loaded.map(item=><div className="truncate" key={item.id} title={item.title}>{item.title}</div>)}
          {loaded.length<preview.ids.length&&<small>还有 {preview.ids.length-loaded.length} 条未在当前列表显示</small>}
        </div>}
        <p><b>按需读取</b>模型可以在当前范围搜索标题或正文，按需阅读。{!personal&&'个人知识不会自动带入项目。'}
          {!!preview?.omitted&&<>快照容量不足，较早的 {preview.omitted} 条不会进入新任务。</>}</p>
        <p className="mod-muted">更改对后续对话和新任务生效。暂停后仍可在这里管理资料。</p>
      </>:action.kind==='delete'?<p>确定从此范围删除「{action.source.title}」吗？已启动任务的快照会保留。</p>:<>
        <label>标题<input aria-label="标题" required value={action.inputs.title} disabled={busy} placeholder="给这条知识命名"
          onChange={e=>show({...action,inputs:{...action.inputs,title:e.target.value}})}/></label>
        <label>正文<textarea aria-label="正文" required rows={8} value={action.inputs.text} disabled={busy}
          placeholder="记录项目约定、参考资料或长期偏好" onChange={e=>show({...action,inputs:{...action.inputs,text:e.target.value}})}/></label>
        <small className="knowledge-count">{count} / 8000</small>
        <label>加载方式<select aria-label="加载方式" value={action.inputs.loading} disabled={busy}
          onChange={e=>show({...action,inputs:{...action.inputs,loading:e.target.value as Loading}})}>
          <option value="on_demand">按需读取</option><option value="startup">启动加载</option>
        </select></label>
        <small className="mod-muted">{enabled===false?'知识库已暂停，重新启用后生效。':
          action.inputs.loading==='startup'?'优先带入新对话轮次和新任务，空间不足时转为按需读取。':'保留在知识库，需要时由模型搜索和读取。'}</small>
        {Array.from(action.inputs.title.trim()).length>120&&<p role="alert">标题最多 120 字。</p>}
      </>}
      {error}
      {newer&&<div className="knowledge-compare">
        <b>服务端新版 · {newer.title}</b><p>{newer.text}</p>
        {action.kind==='editor'&&!newer.masked&&newer.updatedAt?<div className="mod-actions">
          <button type="button" className="mod-button" onClick={()=>start({...action,source:newer,
            inputs:{title:newer.title,text:newer.text,loading:newer.loading}})}>载入新版</button>
          <button type="button" className="mod-button" onClick={()=>start({...action,source:newer})}>以新版为基础继续编辑</button>
        </div>:<small>内容已变更，请关闭后核对新版。</small>}
      </div>}
      {action.kind!=='loading'&&<div className="mod-actions">
        <button className="mod-button" type="button" disabled={busy} onClick={()=>start()}>取消</button>
        <button className="mod-button primary" disabled={!current||!!newer||busy||action.kind==='editor'&&!valid}>
          {busy?'正在处理…':action.kind==='delete'?'确认删除':'保存'}</button>
      </div>}
    </form>
  </Dialog>
  const controls=<>
    <button className="mod-button knowledge-mode" onClick={()=>start({kind:'loading'})} disabled={!current}
      aria-label="如何加载" title="如何加载"><CircleHelp size={15}/><span>{enabled===false?'已暂停':'如何加载'}</span></button>
    <span className="spacer"/>
    <input ref={file} hidden type="file" accept=".md,.markdown,.txt" aria-label="知识文件" onChange={e=>{
      const source=e.target.files?.[0];e.target.value=''
      if(source)void importText(source)
    }}/>
    <button className="mod-button knowledge-import" title="导入 Markdown 或 TXT 文件" aria-label="导入知识文件"
      disabled={!current||reading} onClick={()=>file.current?.click()}><FileUp size={16}/><span>导入</span></button>
    <button aria-label="新建知识" className="mod-button primary" disabled={!current||reading} onClick={()=>start({
      kind:'editor',inputs:{title:'',text:'',loading:'on_demand'},
    })}><Plus size={16}/>新建</button>
  </>
  const edit=active&&<>
    <IconButton label="编辑知识" icon={Pencil} disabled={!active.updatedAt||active.masked}
      onClick={()=>start({kind:'editor',source:active,inputs:{title:active.title,text:active.text,loading:active.loading}})}/>
    <IconButton label="删除知识" icon={Trash2} disabled={!active.updatedAt} onClick={()=>start({kind:'delete',source:active})}/>
  </>
  return {controls,edit,dialog,error:!action&&error}
}
