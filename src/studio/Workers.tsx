import { SettingsContext } from '../shared/settings'
import { mentions } from './assist'
import { useContext, useEffect, useState } from 'react'
import { ArrowUp, ChevronDown, ChevronRight, Copy, Files, ListFilter, Network, Pencil, Play, Plus, Save, Search, X } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Glyph } from '../shared/Glyph'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { usePreference, hasPendingConflict, revealConflict } from '../shared/preferences'
import { Workspace } from '../workspace/Workspace'
import type { Navigate } from '../workspace/tools'
import type { Catalog } from './catalog'
import type { Definition, Workflow } from './types'
import type { StudioHeader } from './FlowStudio'
import { WorkerFields } from './WorkerFields'
import { DispatchLimits } from './DispatchLimits'
import { capabilities } from './seeds'
import './library.css'

type Props={catalog:Catalog; go:Navigate; id?:string}
type EditorTab='settings'|'refs'|'debug'

function workerActions(worker:Definition, open:(tab:EditorTab)=>void, copy:(value:Definition)=>void):ContextAction[] {
  return [
    {label:'编辑配置',icon:Pencil,action:()=>open('settings')},
    {label:'查看引用',icon:Network,action:()=>open('refs')},
    {label:'调试 Worker',icon:Play,action:()=>open('debug')},
    {label:'复制 Worker',icon:Files,action:()=>copy(worker),separator:true},
    {label:'复制提示词',icon:Copy,action:()=>copyText(worker.prompt),disabled:!worker.prompt},
    {label:'复制名称',icon:Copy,action:()=>copyText(worker.name),disabled:!worker.name},
    {label:'复制配置',icon:Copy,action:()=>copyText(JSON.stringify(worker,null,2))},
  ]
}

function CreateWorker({catalog,close,source,go}:Props & {source?:Definition;close:()=>void}) {
  const {model}=useContext(SettingsContext)
  const [name,setName]=useState(source ? source.name+' 副本':'')
  const [description,setDescription]=useState(source?.description??'')
  const used=catalog.workers.some(w=>w.name===name.trim())
  return <Dialog label={source?'复制 Worker':'新建 Worker'} dismiss={close}>
    <form className="mod-form" onSubmit={e=>{
      e.preventDefault()
      if(!name.trim()||used) return
      const id=crypto.randomUUID()
      catalog.saveWorker({...(source??{tools:[],mcp:[],hooks:[],skills:[],delegates:[],model,group:'自定义',glyph:'chip',prompt:description.trim()}),
        name:name.trim(),description:description.trim(),id,
        delegates:source?.delegates.map(target=>target===source.id?id:target)??[]})
      close()
      go('workers',id)
    }}>
      <label>名称<input placeholder="给 Worker 命名" value={name} onChange={e=>setName(e.target.value)} maxLength={30}/></label>
      {used && <span role="alert">已有同名 Worker</span>}
      <label>职责<textarea value={description} onChange={e=>setDescription(e.target.value)} rows={3} placeholder="这个 Worker 负责交付什么？"/></label>
      <div className="mod-actions"><button className="mod-button" type="button" onClick={close}>取消</button>
        <button className="mod-button primary" disabled={used || !name.trim()}>创建</button></div>
    </form>
  </Dialog>
}

function suggest(worker:Definition,text:string,workers:Definition[]) {
  const result={...worker}
  const model=['通用模型','视觉模型','轻量模型','推理模型'].find(m=>text.includes(m))
  const remove=/关闭|取消|移除|禁用/.test(text)
  const instruction=text.match(/(?:补充|追加|添加)(?:一条)?(?:提示词|指令|要求)[，,：:\s]*(.+)/)
  if(instruction) result.prompt=[worker.prompt,instruction[1]].filter(Boolean).join('\n')
  else if (model) result.model=model
  else if (/派发|分发/.test(text)){
    const targets=/自派发|派发给自己|同模板|递归/.test(text)
      ? [worker.id] : mentions(workers,text).filter(w=>w.id!==worker.id).map(w=>w.id)
    result.delegates=remove?worker.delegates.filter(id=>!targets.includes(id)):[...new Set([...worker.delegates,...targets])]
  } else if (/打开|启用|允许|添加|开启/.test(text)||remove) {
    for(const field of ['mcp','skills','tools','hooks'] as const) {
      const matched=[...capabilities[field],...worker[field]].filter(t=>text.includes(t))
      result[field]=remove?worker[field].filter(v=>!matched.includes(v)):[...new Set([...worker[field],...matched])]
    }
  }
  return result
}

function WorkerEditor({worker,catalog,go,copy,flow,tab,setTab}:Props & {
  worker:Definition;copy:(worker:Definition)=>void;flow:Workflow;tab:EditorTab;setTab:(tab:EditorTab)=>void
}) {
  const [saved,setDraft]=usePreference<Definition|null>('worker.draft.'+worker.id,null)
  const value=saved??worker
  const [notice,report]=useState('')
  const [input,setInput]=useState('')
  const [task,setTask]=useState('')
  const [trial,run]=useState('')
  const refs=catalog.flows.filter(f=>f.members.includes(worker.id))
  const removed=refs.flatMap(f=>f.edges.filter(([a,b])=>a===worker.id&&!value.delegates.includes(b)))
  const clash=catalog.workers.some(w=>w.id!==worker.id && w.name===value.name.trim())
  function change(next:Definition) {
    setDraft(next);report('');run('')
  }
  function save() {
    if(hasPendingConflict('worker.draft.'+worker.id))return revealConflict('worker.draft.'+worker.id)
    catalog.saveWorker({...value,name:value.name.trim(),group:value.group.trim()||'自定义'})
    setDraft(null)
    report('已保存，'+refs.length+' 个工作流引用此定义。')
  }
  const error= !value.name.trim() ? '请填写名称' : clash ? '已有同名 Worker' : ''
  const preview = [
    ['需求',trial],['模型',value.model],['提示词',value.prompt],['Skills',value.skills.join('、')],
    ['MCP',value.mcp.join('、')],['Tools',value.tools.join('、')],['Hooks',value.hooks.join('、')],
    ['可派发',catalog.workers.filter(w=>value.delegates.includes(w.id)).map(w=>w.name).join('、')],
  ]
  const previewActions:ContextAction[] = [
    {label:'复制调用预览',icon:Copy,action:()=>copyText(preview.map(([key,v])=>key+'\n'+(v||'未配置')).join('\n\n'))},
    {label:'重新预演',icon:Play,disabled:!task.trim(),action:()=>run(task.trim())},
    {label:'编辑配置',icon:Pencil,action:()=>setTab('settings')},
  ]
  const editActions:ContextAction[] = [
    ...workerActions(value,setTab,copy),
    {label:'保存配置',icon:Save,action:save,disabled:!saved||!!error,separator:true},
    {label:'关闭配置',icon:X,action:()=>go('workers')},
  ]
  return <section className="mod-side worker-edit">
    <header className="mod-title" onContextMenu={e=>menuFor(e,editActions)}>
      <h2 className="truncate">{value.name || '未命名 Worker'}</h2>
      <div className="spacer"/>
      <IconButton label="复制 Worker" icon={Copy} size={15} onClick={()=>copy(value)}/>
      <IconButton label="关闭配置" icon={X} onClick={()=>go('workers')}/>
    </header>
    <div className="worker-options" onContextMenu={e=>menuFor(e,editActions)}>
      <div className="switcher">
        <button aria-pressed={tab==='settings'} onClick={()=>setTab('settings')}>配置</button>
        <button aria-pressed={tab==='refs'} onClick={()=>setTab('refs')}>引用 {refs.length}</button>
        <button aria-pressed={tab==='debug'} onClick={()=>setTab('debug')}>调试</button>
      </div>
      <span className="spacer"/>
      {saved && <button className="mod-button" onClick={()=>{setDraft(null);report('');run('')}}>还原</button>}
      <button className="mod-button primary" disabled={!saved||!!error} onClick={save}>保存</button>
    </div>
    {tab==='settings' ? <WorkerFields worker={value} workers={catalog.workers} change={change}
      limits={flow.members.includes(worker.id)&&<DispatchLimits flow={flow} save={catalog.saveFlow}/>}/> :
      <div className="mod-scroll">
        {tab==='refs' ? <>
          <p className="wf-copy" onContextMenu={e=>menuFor(e,[
            {label:'复制引用列表',icon:Copy,disabled:!refs.length,action:()=>copyText(refs.map(f=>f.name).join('\n'))},
            {label:'编辑配置',icon:Pencil,action:()=>setTab('settings')},
          ])}>已保存的调整将应用于下面的工作流，历史运行记录保持原样。</p>
          {refs.map(f=><button className="mod-row" key={f.id} onClick={()=>go('workflows',f.id)}
            onContextMenu={e=>menuFor(e,[
              {label:'打开工作流',icon:Network,action:()=>go('workflows',f.id)},
              {label:'复制工作流名称',icon:Copy,action:()=>copyText(f.name)},
              {label:'复制工作流说明',icon:Copy,disabled:!f.description,action:()=>copyText(f.description)},
              {label:'复制引用列表',icon:Copy,action:()=>copyText(refs.map(item=>item.name).join('\n'))},
            ])}>
            <Glyph glyph={catalog.workers.find(w=>w.id===f.root)!.glyph}/>
            <span className="mod-row-copy"><b>{f.name}</b><small>{f.root===value.id?'主控':f.edges.filter(([a])=>a===value.id).length+' 条下级派发关系'}</small></span>
            <ChevronRight size={15}/>
          </button>)}
          {!refs.length && <p className="mod-empty">暂无引用</p>}
        </> : <>
          <form className="mod-form" onSubmit={e=>{e.preventDefault();run(task.trim())}}>
            <label>测试需求<textarea rows={3} value={task} placeholder="输入需求，检查本次将提供给 Worker 的上下文" onChange={e=>setTask(e.target.value)}/></label>
            <div className="mod-actions" onContextMenu={e=>menuFor(e,[
              {label:'预演调用',icon:Play,disabled:!task.trim(),action:()=>run(task.trim())},
              {label:'复制测试需求',icon:Copy,disabled:!task.trim(),action:()=>copyText(task)},
            ])}><button className="mod-button primary" disabled={!task.trim()}>预演调用</button></div>
          </form>
          {trial && <section className="worker-preview" onContextMenu={e=>menuFor(e,previewActions)}>
            <h3>调用预览</h3>
            {preview.map(([label,content])=>
              <div key={label} onContextMenu={e=>menuFor(e,[
                {label:'复制'+label,icon:Copy,disabled:!content,action:()=>copyText(content)},
                ...previewActions,
              ])}><span className="mod-label">{label}</span><p>{content||'未配置'}</p></div>)}
          </section>}
        </>}
      </div>}
    <div className="worker-foot">
      {saved && refs.length>0 && <p className="mod-muted truncate" title={refs.map(f=>f.name).join('、')}>
        保存将同步到 {refs.length} 个工作流，包含{refs.slice(0,2).map(f=>f.name).join('、')}{refs.length>2?'等':''}。
      </p>}
      {(notice || error || removed.length>0) && <p role="status" className="mod-muted">{error || (removed.length ? '保存将解除 '+removed.length+' 条已使用的派发关系。' : notice)}</p>}
      {tab==='settings' && <form className="mod-chat" onSubmit={e=>{
        e.preventDefault()
        const next=suggest(value,input.trim(),catalog.workers)
        const changed=JSON.stringify(next)!==JSON.stringify(value)
        if(changed) { change(next);setInput('') }
        report(changed?'已调整草稿，保存后生效。':'没有变动。试试“切换到推理模型”或“追加提示词 先检查现有组件”。')
      }}>
        <input aria-label="协助调整配置" value={input} onChange={e=>setInput(e.target.value)} placeholder="描述调整，例如启用版本管理…"/>
        <IconButton icon={ArrowUp} label="更新配置草稿" disabled={!input.trim()} type="submit"/>
      </form>}
    </div>
  </section>
}

export function Workers({catalog,go,id,flow,heading}:Props & {flow:Workflow;heading:StudioHeader}) {
  const [local,setLocal]=useState(false)
  const [query,setQuery]=useState('')
  const [group,filter]=useState('')
  const [modal,setModal]=useState<'new'|Definition>()
  const [tab,setTab]=useState<EditorTab>('settings')
  function open(w:Definition,next:EditorTab) {
    setTab(next)
    if(w.id!==id)go('workers',w.id)
  }
  const [sort,setSort]=useState<'default'|'uses'|'name'>('default')
  const groups=['', ...new Set(catalog.workers.map(w=>w.group))]
  const worker=catalog.workers.find(w=>w.id===id)
  const uses=(worker:Definition)=>catalog.flows.filter(f=>f.members.includes(worker.id)).length
  const rows=catalog.workers.filter(w=>(!local || flow.members.includes(w.id)) && (!group||w.group===group)&&
    [w.name,w.description,w.group,w.model,...w.skills,...w.mcp,...w.tools].join(' ').toLowerCase().includes(query.toLowerCase().trim()))
  if(sort==='uses') rows.sort((a,b)=>uses(b)-uses(a))
  if(sort==='name') rows.sort((a,b)=>a.name.localeCompare(b.name,'zh'))
  const sortActions:ContextAction[]=[
    {label:'默认排序',disabled:sort==='default',action:()=>setSort('default')},
    {label:'按引用次数',disabled:sort==='uses',action:()=>setSort('uses')},
    {label:'按名称',disabled:sort==='name',action:()=>setSort('name')},
  ]
  useEffect(()=>{
    function escape(e:KeyboardEvent){
      if(e.key==='Escape'&&worker&&!document.querySelector('dialog[open],[role=menu]'))go('workers')
    }
    window.addEventListener('keydown',escape)
    return ()=>window.removeEventListener('keydown',escape)
  },[worker,go])
  const header=<>
    {heading(<button className="mod-button primary" aria-label="新建 Worker" onClick={()=>setModal('new')}
      onContextMenu={e=>menuFor(e,[
        {label:'新建 Worker',icon:Plus,action:()=>setModal('new')},
        ...(worker?[{label:'复制 Worker',icon:Files,action:()=>setModal(worker)}]:[]),
      ])}><Plus size={16}/>新建<span className="wf-new-label">Worker</span></button>)}
    <div className="mod-rail lib-filter" onContextMenu={e=>{
      const target=e.target as Element
      if(target.closest('input,textarea,.mod-search'))return
      if(target.closest('[aria-label="按类别筛选"]')) {
        menuFor(e,groups.map(g=>({label:g||'全部类别',action:()=>filter(g),disabled:g===group})))
      } else if(target.closest('[aria-label="清除搜索"]')) {
        menuFor(e,[{label:'清除搜索',icon:X,action:()=>setQuery('')}])
      } else menuFor(e,[
        {label:local?'显示全部 Worker':'仅看当前工作流',icon:ListFilter,action:()=>setLocal(!local)},
        ...sortActions,
      ])
    }}>
      <div className="lib-scope"><div className="switcher" role="group" aria-label="Worker 范围">
        <button aria-pressed={!local} onClick={()=>setLocal(false)}>全部 {catalog.workers.length}</button>
        <button aria-pressed={local} onClick={()=>setLocal(true)}>当前工作流 {flow.members.length}</button>
      </div></div>
      <label className="mod-search"><Search size={16}/><input placeholder="搜索名称、技能或工具" aria-label="搜索 Worker" value={query} onChange={e=>setQuery(e.target.value)}/></label>
      {query && <IconButton icon={X} label="清除搜索" onClick={()=>setQuery('')}/>}
      <Menu label="按类别筛选" className="mod-button" choices={groups.map(g=>({label:g||'全部类别',selected:group===g,action:()=>filter(g)}))}>
        {group||'全部类别'}<ChevronDown size={14}/></Menu>
      <Menu label="Worker 排序" className="icon-button" choices={[
        {label:'默认排序',selected:sort==='default',action:()=>setSort('default')},
        {label:'按引用次数',selected:sort==='uses',action:()=>setSort('uses')},
        {label:'按名称',selected:sort==='name',action:()=>setSort('name')},
      ]}><ListFilter size={16}/></Menu>
    </div>
    <div className="lib-grid lib-labels mod-pad" onContextMenu={e=>menuFor(e,sortActions)}><span>名称与职责</span><span className="lib-category">类别</span><span className="lib-model">模型</span><span className="lib-skills">技能与工具</span><span>引用</span></div>
  </>
  const list=<div className="mod-pad lib-list">{rows.map(w=><button key={w.id} className="lib-grid lib-entry"
    aria-pressed={worker===w} onClick={()=>open(w,'settings')} title={w.description}
    onContextMenu={e=>menuFor(e,workerActions(w,next=>open(w,next),setModal))}>
    <span className="lib-main"><Glyph glyph={w.glyph}/><span className="mod-row-copy">
      <b className="truncate">{w.name}</b><small className="truncate">{w.description}</small>
    </span></span>
    <span className="lib-category truncate">{w.group}</span>
    <span className="lib-model">{w.model}</span>
    <span className="lib-skills">{w.skills.length} 项技能，{w.tools.length} 个工具</span>
    <span>{uses(w)}</span><ChevronRight size={15}/>
  </button>)}{!rows.length&&<p className="mod-empty">找不到匹配的 Worker</p>}</div>
  return <><Workspace header={header} panels={[{id:'workers',content:list}]} split="preview"
    companion={worker&&<WorkerEditor key={worker.id} worker={worker} flow={flow} go={go} catalog={catalog} copy={setModal} tab={tab} setTab={setTab}/>}/>
    {modal && <CreateWorker catalog={catalog} go={(tool,workerId)=>{
      setLocal(false);setQuery('');filter('');setTab('settings');go(tool,workerId)
    }} close={()=>setModal(undefined)} source={modal==='new'?undefined:modal}/>}
  </>
}

