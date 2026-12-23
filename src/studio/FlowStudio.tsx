import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { ArrowUp, Check, ChevronDown, ChevronRight, CircleAlert, Copy, Ellipsis, History, Network, Pencil, Play, Plus, Redo2, Repeat2, Search, SlidersHorizontal, Undo2, X } from 'lucide-react'
import { Glyph } from '../shared/Glyph'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Clipboard, FileText, Unlink, Minus, ClipboardList } from 'lucide-react'
import { Workspace } from '../workspace/Workspace'
import { DesignCanvas } from './DesignCanvas'
import { DispatchLimits } from './DispatchLimits'
import { changeEdge, dropMember, inspectFlow } from './flowRules'
import type { Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import { workflowViews, type WorkflowView, type Comparison } from '../workspace/tools'
import type { Catalog } from './catalog'
import type { Definition, Workflow } from './types'
import { capabilities } from './seeds'
import { assist } from './assist'
import './studio.css'

import { Workers } from './Workers'
import { Compare } from '../analysis/Compare'
import { usePreference } from '../shared/preferences'

type Props={catalog:Catalog; monitor:Monitor; store:ConversationStore; track:Monitor['select']; dots:boolean}
export type StudioHeader = (actions:ReactNode)=>ReactNode
type Edit='new'|'copy'|'rename'
function FlowDialog({flow,mode,catalog,close,save}:{
  flow:Workflow;mode:Edit;catalog:Catalog;close:()=>void;save:(flow:Workflow)=>void
}) {
  const [name,setName]=useState(mode==='new'?'':flow.name+(mode==='copy'?' 副本':''))
  const [description,setDescription]=useState(mode==='new'?'':flow.description)
  const [root,setRoot]=useState(flow.root)
  const taken=catalog.flows.some(f=>f.name===name.trim() && (mode!=='rename'||f.id!==flow.id))
  return <Dialog label={mode==='new'?'新建工作流':mode==='copy'?'复制工作流':'编辑工作流'} dismiss={close}>
    <form className="mod-form" onSubmit={e=>{
      e.preventDefault()
      if (!name.trim() || taken) return
      save({...flow,id:mode==='rename'?flow.id:crypto.randomUUID(),name:name.trim(),description:description.trim(),root,
        ...(mode==='new'?{members:[root],edges:[],hooks:[],maxDepth:undefined,maxWorkers:undefined}:{} )})
    }}>
      <label>名称<input value={name} onChange={e=>setName(e.target.value)} maxLength={44} placeholder="工作流名称"/></label>
      {taken && <span role="alert">这个名称已被使用</span>}
      {mode==='new' && <label>主控 Worker<select value={root} onChange={e=>setRoot(e.target.value)}>
        {catalog.workers.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
      </select></label>}
      <label>用途<textarea rows={2} value={description} onChange={e=>setDescription(e.target.value)} placeholder="描述交付目标"/></label>
      <div className="mod-actions"><button type="button" className="mod-button" onClick={close}>取消</button>
        <button className="mod-button primary" disabled={!name.trim()||taken}>{mode==='rename'?'保存':'创建'}</button></div>
    </form>
  </Dialog>
}

function CheckRun({flow,workers,select}:{ flow:Workflow;workers:Definition[];select:(id:string)=>void }) {
  const result=inspectFlow(flow,workers)
  const [input,setInput]=useState('')
  const [task,setTask]=useState('')
  return <>
    <h3>{flow.name}</h3>
    {result.issues.length ? <><p className="wf-problem">发现 {result.issues.length} 个问题</p>
      {result.issues.map((msg,i)=><p className="wf-notice" key={i}>{msg}</p>)}</> :
      <p className="wf-pass"><Check size={16}/>{result.reachable.length} 个定义均可达，派发关系有效</p>}
    <p className="mod-muted wf-preview-limits">配置检查只核对引用、权限和派发结构。预演不会执行真实评测，也不替代正式验收。</p>
    {(flow.maxDepth || flow.maxWorkers) && <p className="mod-muted wf-preview-limits">
      主控深度 0，最大深度 {flow.maxDepth??'未设置'}，实例上限 {flow.maxWorkers??'未设置'}
    </p>}
    <form className="mod-form wf-sim" onSubmit={e=>{e.preventDefault();setTask(input.trim())}}>
      <label>测试需求<textarea value={input} rows={3} placeholder="输入一条需求，模拟派发顺序" onChange={e=>setInput(e.target.value)}/></label>
      <div className="mod-actions"><button className="mod-button primary" disabled={!input.trim()||!!result.issues.length}>模拟派发</button></div>
    </form>
    {task && !result.issues.length && <div className="wf-plan">
      <h3>派发预演</h3><p>{task}</p>
      <p className="mod-muted">按可达关系预演，每个定义展示一次。不会创建实际运行。</p>
      {result.order.map(id=>{
        const w=workers.find(worker=>worker.id===id)!
        const parents=flow.edges.filter(([a,b])=>b===id&&a!==id).map(([a])=>workers.find(worker=>worker.id===a)?.name)
        const repeat=flow.edges.some(([a,b])=>a===id&&b===id)
        return <button key={id} className="mod-row" onClick={()=>select(id)} onContextMenu={e=>menuFor(e,[
          {label:'配置派发',icon:Network,action:()=>select(id)},
          {label:'复制提示词',icon:FileText,disabled:!w.prompt,action:()=>copyText(w.prompt)},
        ])}><Glyph glyph={w.glyph}/>
          <span className="mod-row-copy"><b>{w.name}</b><small>{parents.length?'来自'+parents.join('、'):'接收测试需求'}{repeat&&'，可自派发至深度 '+flow.maxDepth}</small></span>
          <ChevronRight size={15}/></button>
      })}
      {flow.hooks.length>0 && <p>运行钩子包括{flow.hooks.join('、')}。</p>}
    </div>}
  </>
}

export function FlowStudio({catalog,monitor,dots,store,track}:Props) {
  const {flows,workers,saveFlow}=catalog
  const flow=flows.find(f=>f.id===monitor.item)??flows[0]
  const view=monitor.workflowView??'design'
  const [kind,mode]=usePreference<Comparison>('compare.'+flow.id+'.kind','flow')
  const latest=catalog.versions[flow.id].at(-1)!
  const choose=(id:string)=>monitor.openWorkflow(id,view,monitor.comparison)
  const editWorker=(id:string)=>monitor.openWorkflow(flow.id,'workers',id)
  const worker=(key:string)=>workers.find(w=>w.id===key)!
  const [panel,setPanel]=useState<string>()
  const [edit,setEdit]=useState<Edit>()
  const [query,setQuery]=useState('')
  const [input,setInput]=useState('')
  const [reply,setReply]=useState('')
  const [past,setPast]=useState<Workflow[]>([])
  const [future,setFuture]=useState<Workflow[]>([])
  const selected=workers.find(w=>w.id===panel && flow.members.includes(w.id))
  const permission=selected?.delegates.includes(selected.id)??false
  const selfEnabled=!!selected && flow.edges.some(([from,to])=>from===selected.id && to===selected.id)
  const issues=useMemo(()=>inspectFlow(flow,workers).issues,[flow,workers])
  function show(next?:string) {setQuery('');setPanel(next)}
  useEffect(()=>{
    if(view!=='design')return
    function escape(e:KeyboardEvent) {
      if(e.key==='Escape' && !document.querySelector('dialog[open],[role="menu"]')) show()
    }
    window.addEventListener('keydown',escape)
    return ()=>window.removeEventListener('keydown',escape)
  },[view])
  function apply(next:Workflow) {
    setPast(old=>[...old.slice(-39),flow]); setFuture([]); saveFlow(next); setReply('')
  }
  function travel(redo:boolean) {
    const next=(redo?future:past).at(-1)
    if(!next) return
    setPast(redo?[...past,flow]:past.slice(0,-1))
    setFuture(redo?future.slice(0,-1):[...future,flow])
    saveFlow(next,redo?'重做编排':'撤销编排')
    show();setReply('')
  }
  function switchEdge(parent:string,child:string) {
    const result=changeEdge(flow,workers,parent,child)
    if(result.error) {setReply(result.error);return}
    apply(result.flow)
  }
  function execute() {
    if (!input.trim()) return
    const result=assist(flow,workers,input,selected?.id)
    if (result.changed) apply(result.changed)
    if (result.debug) show('debug')
    else if(result.select) show(result.select)
    else if(result.changed) show()
    setReply(result.reply);setInput('')
  }
  const candidates=workers.filter(w=>w.id!==flow.root && !flow.members.includes(w.id) &&
    [w.name,w.group,w.description].some(s=>s.toLowerCase().includes(query.toLowerCase())))
  const manage:ContextAction[]=[
    {label:'新建工作流',icon:Plus,action:()=>setEdit('new')},
    {label:'复制工作流',icon:Copy,action:()=>setEdit('copy')},
    {label:'编辑工作流',icon:Pencil,action:()=>setEdit('rename')},
  ]
  const compare:ContextAction={label:'查看版本差异',icon:History,action:()=>monitor.openWorkflow(flow.id,'compare','diff')}
  function nodeActions(w:Definition):ContextAction[] {
    return [
      {label:panel===w.id?'关闭派发配置':'配置派发',icon:Network,action:()=>show(panel===w.id?undefined:w.id)},
      {label:'编辑共享定义',icon:Pencil,action:()=>editWorker(w.id)},
      {label:'复制提示词',icon:FileText,disabled:!w.prompt,separator:true,action:()=>copyText(w.prompt)},
      {label:'复制 Worker 名称',icon:Clipboard,action:()=>copyText(w.name)},
      ...(w.id!==flow.root?[{label:'移除引用',icon:Minus,separator:true,action:()=>{
        apply(dropMember(flow,w.id))
        if(panel===w.id)show()
      }}]:[]),
    ]
  }
  function linkActions(parent:Definition,child:Definition):ContextAction[] {
    const connected=flow.edges.some(([a,b])=>a===parent.id && b===child.id)
    return [
      {label:'配置'+parent.name,icon:Network,disabled:panel===parent.id,action:()=>show(parent.id)},
      ...(child!==parent?[{label:'配置'+child.name,icon:Network,disabled:panel===child.id,action:()=>show(child.id)}]:[]),
      {label:'复制派发关系',icon:Clipboard,action:()=>copyText(parent.name+' 派发给 '+child.name)},
      {label:!connected?'启用派发':child===parent?'停用自派发':'断开派发关系',icon:connected?Unlink:Plus,
        separator:true,action:()=>switchEdge(parent.id,child.id)},
    ]
  }
  const canvasActions:ContextAction[]=[
    {label:'添加 Worker',icon:Plus,action:()=>show('add')},
    {label:'调试工作流',icon:Play,action:()=>show('debug')},
    {label:'工作流 Hooks',icon:SlidersHorizontal,action:()=>show('hooks')},
    {label:'撤销编排',icon:Undo2,separator:true,disabled:!past.length,action:()=>travel(false)},
    {label:'重做编排',icon:Redo2,disabled:!future.length,action:()=>travel(true)},
  ]
  const heading:StudioHeader=actions=><header className="mod-head wf-header" onContextMenu={e=>{
    if(!(e.target as Element).closest('.wf-picker,.wf-header h1,[aria-label="管理工作流"],.wf-views button'))return
    const picker=e.currentTarget.querySelector<HTMLButtonElement>('.wf-picker')
    menuFor(e,[
      {label:'切换工作流',icon:Network,action:()=>picker?.click()},
      ...manage,compare,
      {label:'复制工作流名称',icon:Clipboard,separator:true,action:()=>copyText(flow.name)},
      {label:'复制编排配置',icon:ClipboardList,action:()=>copyText(JSON.stringify(flow,null,2))},
    ])
  }}>
    <h1>工作流</h1><ChevronRight size={15} className="wf-crumb"/>
    <Menu label="选择工作流" className="mod-button wf-picker" align="left"
      choices={flows.map(f=>({label:f.name,selected:f===flow,action:()=>choose(f.id)}))}>
      <span className="truncate">{flow.name}</span><ChevronDown size={15}/>
    </Menu>
    <Menu label="管理工作流" className="icon-button" align="left" choices={manage}><Ellipsis size={17}/></Menu>
    <nav className="wf-views" aria-label="工作流功能">
      {(Object.keys(workflowViews) as WorkflowView[]).map(tab=><button key={tab}
        aria-current={tab===view?'page':undefined} onClick={()=>monitor.openWorkflow(flow.id,tab)}>
        {workflowViews[tab]}
      </button>)}
    </nav>
    <span className="spacer"/>
    <div className="mod-actions">{actions}</div>
    {edit && <FlowDialog flow={flow} catalog={catalog} mode={edit} close={()=>setEdit(undefined)} save={f=>{
      if(f.id===flow.id)apply(f)
      else {saveFlow(f);monitor.openWorkflow(f.id,'design')}
      setEdit(undefined)
    }}/>}
  </header>

  if (view==='workers') return <Workers catalog={catalog} go={monitor.openTool}
    id={monitor.definition} flow={flow} heading={heading}/>
  if (view==='compare') return <Compare catalog={catalog} store={store} monitor={monitor}
    track={track} flow={flow} heading={heading} kind={monitor.comparison??kind} mode={next=>{
      mode(next)
      monitor.openWorkflow(flow.id,'compare',next)
    }}/>

  const header=heading(<>
    <button className="mod-button wf-add" onContextMenu={e=>menuFor(e,canvasActions)} onClick={()=>show('add')} aria-label="添加 Worker"><Plus size={16}/><span>添加 Worker</span></button>
    <button className="mod-button primary" onContextMenu={e=>menuFor(e,canvasActions)} onClick={()=>show('debug')}><Play size={14}/>调试</button>
  </>)
  const content=<>
    <div className="mod-rail wf-rail" onContextMenu={e=>menuFor(e,[...canvasActions,compare,
      {label:'复制工作流用途',icon:Clipboard,disabled:!flow.description,action:()=>copyText(flow.description)},
    ])}>
      <span className="truncate" title={flow.description}>{flow.description || '从主控开始配置派发关系'}</span>
      <span className="spacer"/>
      {issues.length>0 && <button className="mod-button" onClick={()=>show('debug')}><CircleAlert size={15}/>{issues.length} 项</button>}
      <button className="mod-button wf-revisions" aria-label="查看版本差异"
        title={'查看版本差异，当前 v'+latest.version} onClick={()=>{
          mode('diff')
          monitor.openWorkflow(flow.id,'compare')
        }}><History size={15}/><span>v{latest.version}</span></button>
      <IconButton icon={Undo2} label="撤销编排" onClick={()=>travel(false)} disabled={!past.length}/>
      <IconButton icon={Redo2} label="重做编排" onClick={()=>travel(true)} disabled={!future.length}/>
      <IconButton icon={SlidersHorizontal} label="工作流 Hooks" onClick={()=>show('hooks')} aria-pressed={panel==='hooks'}/>
    </div>
    <DesignCanvas canvasActions={canvasActions} nodeActions={nodeActions} linkActions={linkActions}
      flow={flow} workers={workers} selected={selected?.id} onSelect={key=>show(key===panel ? undefined:key)} dots={dots}/>
    <div className="wf-prompt mod-pad">
      {reply && <div className="wf-reply" role="status">{reply}<IconButton icon={X} label="收起回复" size={14} onClick={()=>setReply('')}/></div>}
      <form className="mod-chat" onSubmit={e=>{e.preventDefault();execute()}}>
        <input aria-label="描述工作流调整" placeholder="让 Agent 调整工作流，或输入“检查编排”…" value={input} onChange={e=>setInput(e.target.value)}/>
        <IconButton type="submit" icon={ArrowUp} label="发送编排指令" disabled={!input.trim()}/>
      </form>
    </div>
  </>
  const side=panel && <section className="mod-side">
    <div className="mod-title"><h2>{selected?'派发配置':panel==='add'?'从库中引用':panel==='hooks'?'工作流 Hooks':'工作流调试'}</h2>
      <span className="spacer"/><IconButton label="关闭编排详情" icon={X} onClick={()=>show()}/></div>
    <div className="mod-scroll" key={panel}>
      {selected && <>
        <div className="wf-worker" onContextMenu={e=>menuFor(e,nodeActions(selected))}><Glyph glyph={selected.glyph}/><div><h3>{selected.name}</h3><span className="mod-muted">{selected.model}</span></div></div>
        <p className="wf-copy">{selected.description}</p>
        <span className="mod-label">可派发的子 Worker</span>
        {!selected.delegates.length && <p className="wf-copy">这个 Worker 没有子级派发权限。</p>}
        <details className="wf-recurse" onContextMenu={e=>{
          const control=(e.target as Element).closest<HTMLButtonElement>('button[role=switch]')
          if(!control)return
          const enabled=control.getAttribute('aria-checked')==='true'
          const shared=control.getAttribute('aria-label')==='允许同模板自派发'
          menuFor(e,[
            {label:(enabled?'关闭':'开启')+(shared?'共享自派发权限':'当前工作流自派发'),icon:Repeat2,disabled:control.disabled,action:()=>control.click()},
            {label:'编辑共享定义',icon:Pencil,action:()=>editWorker(selected.id)},
          ])
        }} open={permission || selfEnabled || selected.id===flow.root && !!flow.maxDepth}>
          <summary><Repeat2 size={15}/>同模板自派发<span className="spacer"/>
            <span className="mod-muted">{selfEnabled?'深度上限 '+flow.maxDepth:'未启用'}</span><ChevronRight size={14}/>
          </summary>
          <button role="switch" aria-label="允许同模板自派发" aria-checked={permission} className="mod-row"
            onClick={()=>{
              const delegates=permission ? selected.delegates.filter(id=>id!==selected.id) : [...selected.delegates,selected.id]
              catalog.saveWorker({...selected,delegates})
              setReply(permission?'已关闭共享权限，并解除引用此定义的自派发连线。':'已更新共享定义。设置最大深度后可在当前工作流启用。')
            }}>
            <span className="mod-row-copy"><b>允许同模板自派发</b>
              <small>共享给 {flows.filter(f=>f.members.includes(selected.id)).length} 个工作流，关闭时同步解除该模板的自派发连线。</small>
            </span>
            <span className="mod-toggle" aria-checked={permission}/>
          </button>
          {(permission || selfEnabled || selected.id===flow.root) &&
            <DispatchLimits flow={flow} save={apply}/>}
          {(permission || selfEnabled) && <button className="mod-row" role="switch" aria-label="当前工作流启用自派发"
            disabled={!selfEnabled && !flow.maxDepth} aria-checked={selfEnabled}
            onClick={()=>switchEdge(selected.id,selected.id)}>
            <span className="mod-row-copy"><b>当前工作流启用自派发</b>
              <small>{flow.maxDepth?'每个子实例都要有独立的需求。':'请先设置并应用最大深度。'}</small>
            </span><span className="mod-toggle" aria-checked={selfEnabled}/>
          </button>}
        </details>
        {selected.delegates.filter(child=>child!==selected.id).map(child=>{
          const target=worker(child)
          const checked=flow.edges.some(([a,b])=>a===selected.id && b===child)
          return <button key={child} role="switch" aria-checked={checked} className="mod-row"
            onContextMenu={e=>menuFor(e,linkActions(selected,target))}
            onClick={()=>switchEdge(selected.id,child)}>
            <Glyph glyph={target.glyph}/><span className="mod-row-copy"><b>{target.name}</b>
            <small>{flow.members.includes(child)?'已在当前工作流':'启用时引用'}</small></span>
            <span className="mod-toggle" aria-checked={checked}/></button>
        })}
        {selected.id!==flow.root && <>
          <span className="mod-label">由谁派发</span>
          {workers.filter(w=>w.id!==selected.id&&flow.members.includes(w.id)&&w.delegates.includes(selected.id)).map(w=>
            <button className="mod-row" key={w.id} onClick={()=>switchEdge(w.id,selected.id)}
              onContextMenu={e=>menuFor(e,linkActions(w,selected))}>
              <Network size={15}/>{w.name}<span className="spacer"/>{flow.edges.some(([a,b])=>a===w.id&&b===selected.id)?<Check size={16}/>:<Plus size={16}/>}
            </button>)}
        </>}
        <div className="wf-worker-actions">
          <button className="mod-button" onClick={()=>editWorker(selected.id)}>编辑共享定义<ChevronRight size={14}/></button>
          {selected.id!==flow.root && <button className="mod-button" onClick={()=>{apply(dropMember(flow,selected.id)); show()}}>移除引用</button>}
        </div>
      </>}
      {panel==='debug' && <CheckRun flow={flow} workers={workers} select={show}/>}
      {panel==='hooks' && <>
        <p className="wf-copy">在当前工作流中启用自动执行的规则。</p>
        {capabilities.hooks.map(h=>{
          const checked=flow.hooks.includes(h)
          const toggle=()=>apply({...flow,hooks:checked?flow.hooks.filter(x=>x!==h):[...flow.hooks,h]})
          return <button className="mod-row" key={h} role="switch" aria-checked={checked}
            onContextMenu={e=>menuFor(e,[
              {label:checked?'停用 Hook':'启用 Hook',icon:checked?Minus:Plus,action:toggle},
              {label:'复制 Hook 名称',icon:Clipboard,action:()=>copyText(h)},
            ])}
            onClick={toggle}>
            <span className="truncate">{h}</span><span className="spacer"/><span className="mod-toggle" aria-checked={checked}/></button>
        })}
      </>}
      {panel==='add' && <>
        <label className="mod-search"><Search size={16}/><input placeholder="搜索 Worker" value={query} onChange={e=>setQuery(e.target.value)}/></label>
        {candidates.map(w=>{
          const eligible=workers.filter(p=>flow.members.includes(p.id)&&p.delegates.includes(w.id))
          const from=eligible.find(p=>p.id===flow.root)??eligible[0]
          const include=()=>{
            if (from) switchEdge(from.id,w.id)
            else {apply({...flow,members:[...flow.members,w.id]});setReply('已引用'+w.name+'。请为上级 Worker 开启相应派发权限。')}
            show(w.id)
          }
          return <button key={w.id} className="mod-row" onClick={include}
            onContextMenu={e=>menuFor(e,[
              {label:'引用这个 Worker',icon:Plus,action:include},
              {label:'编辑共享定义',icon:Pencil,action:()=>editWorker(w.id)},
              {label:'复制提示词',icon:FileText,action:()=>copyText(w.prompt)},
            ])}>
            <Glyph glyph={w.glyph}/><span className="mod-row-copy"><b>{w.name}</b><small>{from?'由'+from.name+'派发':'待配置派发'}</small></span>
            <Plus size={16}/></button>
        })}
        {!candidates.length && <p className="mod-empty">没有可添加的 Worker</p>}
      </>}
    </div>
  </section>
  return <Workspace header={header} panels={[{id:'workflow',content}]} companion={side}/>
}

