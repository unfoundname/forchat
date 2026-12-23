import { useState } from 'react'
import { ArrowRight, BookOpen, Check, ChevronRight, Copy, CopyPlus, FolderClosed, History, Pencil, Play, Plus, Power, Puzzle, Repeat2, Workflow, X } from 'lucide-react'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import { PageTabs } from '../shared/PageTabs'
import type { Monitor } from '../dispatch/model'
import { today, type Memory } from '../knowledge/model'
import { usePreference } from '../shared/preferences'
import { Dialog, IconButton } from '../shared/ui'
import { Glyph, type GlyphName } from '../shared/Glyph'
import type { Catalog } from '../studio/catalog'
import { inspectFlow } from '../studio/flowRules'
import { Workspace } from '../workspace/Workspace'
import { plugins as initialPlugins, rules as initialRules, type Rule, type Plugin } from './data'
import './extensions.css'

type Props = { catalog:Catalog; monitor:Monitor; memory:Memory }
type Match = { rule:Rule; flowName:string; reason?:string; noteId?:string }
type Receipt = { id:string; time:string; pluginId?:string; plugin:string; event:string; payload:string; matches:Match[] }
type Detail = {id:string;panel:'test'|'plugin'|'log';source:string;event:string;payload:string;record?:Receipt}

function Toggle({name,on,change}:{name:string;on:boolean;change:()=>void}) {
  return <button type="button" className="mod-toggle" role="switch" aria-checked={on} aria-label={name} onClick={change}/>
}

function RuleDialog({rule,save,close,catalog,plugins,projects}:{
  projects:string[];
  rule:Rule;save:(row:Rule)=>void;close:()=>void;catalog:Catalog;plugins:Plugin[]
}) {
  const [row,set]=useState(rule)
  const plugin=plugins.find(p=>p.id===row.plugin)!
  return <Dialog label={rule.id?'编辑触发器':'新建触发器'} dismiss={close} className="ext-dialog">
    <form className="mod-form" onSubmit={e=>{
      e.preventDefault()
      if(row.name.trim())save({...row,id:row.id||crypto.randomUUID(),name:row.name.trim(),keyword:row.keyword.trim()})
    }}>
      <label>名称<input value={row.name} placeholder="例如，收藏网页后整理素材" maxLength={60} onChange={e=>set({...row,name:e.target.value})}/></label>
      <div className="ext-fields">
        <label>插件<select value={row.plugin} onChange={e=>{
          const p=plugins.find(item=>item.id===e.target.value)!
          set({...row,plugin:p.id,event:p.events[0]})
        }}>{plugins.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <label>触发事件<select value={row.event} onChange={e=>set({...row,event:e.target.value})}>
          {plugin.events.map(ev=><option key={ev}>{ev}</option>)}
        </select></label>
      </div>
      <label>匹配词<input value={row.keyword} onChange={e=>set({...row,keyword:e.target.value})} placeholder="留空时接收该事件的全部内容"/></label>
      <div className="ext-fields">
        <label>工作流<select value={row.flow} onChange={e=>set({...row,flow:e.target.value})}>
          {catalog.flows.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}
        </select></label>
        <label>目标项目<select value={row.project} onChange={e=>set({...row,project:e.target.value})}>
          {projects.map(p=><option key={p}>{p}</option>)}
        </select></label>
      </div>
      <div className="ext-toggle">同时将原文存入项目知识库<Toggle name="存入知识库" on={row.archive} change={()=>set({...row,archive:!row.archive})}/></div>
      <div className="ext-toggle">启用触发器<Toggle name="启用触发器" on={row.enabled} change={()=>set({...row,enabled:!row.enabled})}/></div>
      {!plugin.enabled && <span className="mod-muted">来源插件已停用，重新启用插件后生效。</span>}
      <div className="mod-actions"><button type="button" className="mod-button" onClick={close}>取消</button>
        <button className="mod-button primary" disabled={!row.name.trim()}>保存</button></div>
    </form>
  </Dialog>
}

function RouteMap({route}:{route:{label:string;value:string;icon:GlyphName;click:()=>void}[]}) {
  return <div className="ext-route">
    {route.map(({label,value,icon,click},i)=><div key={label} className="ext-step">
      {!!i&&<span className="ext-arr"><ArrowRight size={14}/></span>}
      <button className="ext-node" onClick={click} title={value} onContextMenu={e=>menuFor(e,[
        {label:i===1?'模拟事件':'查看'+label,icon:i===1?Play:ArrowRight,action:click},
        {label:'复制名称',icon:Copy,action:()=>copyText(value)},
      ])}>
        <Glyph glyph={icon}/><strong className="truncate">{value}</strong><small>{label}</small>
      </button>
    </div>)}
  </div>
}

export function Extensions({catalog,memory,monitor}:Props) {
  const [plugins,updatePlugins]=usePreference('plugins',initialPlugins)
  const [rules,updateRules]=usePreference('triggers',initialRules)
  const [records,saveRecords]=usePreference<Receipt[]>('event-history',[])
  const [active,setActive]=useState(monitor.item || rules[0].id)
  const rule=rules.find(item=>item.id===active)??rules[0]
  const tab=monitor.item==='history' ? 'history' : monitor.item==='rules' || rules.some(r=>r.id===monitor.item) ? 'rules' : 'plugins'
  function choose(next:'rules'|'plugins'|'history') {
    monitor.openTool('plugins',next==='plugins'?undefined:next)
    focus(undefined)
  }
  const [edit,open]=useState<Rule>()
  const [pages,setPages]=useState<Detail[]>([])
  const [pageId,focus]=useState<string>()
  const page=pages.find(p=>p.id===pageId)
  const {panel,source=rule.plugin,event=rule.event,payload='',record}=page??{}
  const plugin=(id:string)=>plugins.find(p=>p.id===id)!
  const flow=(id:string)=>catalog.flows.find(f=>f.id===id)!
  const selected=plugin(source)
  function visit(next:Detail) {
    setPages(old=>old.some(p=>p.id===next.id)?old:[...old,next])
    focus(next.id)
  }
  function patch(next:Partial<Detail>) {
    setPages(old=>old.map(p=>p.id===pageId?{...p,...next}:p))
  }
  function close(ids:string[]) {
    const rest=pages.filter(p=>!ids.includes(p.id))
    setPages(rest)
    if(page&&ids.includes(page.id))focus(rest[Math.min(pages.indexOf(page),rest.length-1)]?.id)
  }
  function startTest(id=rule.plugin,type=rule.event,prior?:Receipt) {
    const existing=!prior&&pages.find(p=>p.panel==='test'&&p.source===id&&p.event===type&&!p.id.startsWith('replay-'))
    if(existing)return focus(existing.id)
    const key=(prior?'replay-':'test-')+crypto.randomUUID()
    visit({id:key,panel:'test',source:id,event:type,payload:prior?.payload??plugin(id).sample})
  }
  function toggle(p:Plugin) {
    updatePlugins(all=>all.map(it=>it.id===p.id?{...it,enabled:!p.enabled}:it))
  }
  function info(p:Plugin) { visit({id:p.id,panel:'plugin',source:p.id,event:p.events[0],payload:''}) }
  function origin(log:Receipt) {
    return plugins.find(p=>log.pluginId?p.id===log.pluginId:p.name===log.plugin)
  }
  function inspect(log:Receipt) {
    visit({id:log.id,panel:'log',source:origin(log)?.id??rule.plugin,event:log.event,payload:log.payload,record:log})
  }
  function toggleRule(r:Rule) {
    updateRules(old=>old.map(t=>t.id===r.id?{...t,enabled:!t.enabled}:t))
  }
  function bind(p:Plugin,event=p.events[0]) {
    open({...rule,id:'',name:'',keyword:'',enabled:true,archive:false,plugin:p.id,event})
  }
  function pluginActions(p:Plugin):ContextAction[] {
    return [
      {label:'查看插件详情',icon:Puzzle,action:()=>info(p)},
      {label:'绑定工作流',icon:Plus,action:()=>bind(p)},
      {label:'模拟事件',icon:Play,action:()=>startTest(p.id,p.events[0])},
      {label:'复制访问范围',icon:Copy,separator:true,action:()=>copyText(p.permission)},
      {label:p.enabled?'停用插件':'启用插件',icon:Power,action:()=>toggle(p)},
    ]
  }
  function ruleActions(r:Rule):ContextAction[] {
    return [
      {label:'编辑触发器',icon:Pencil,action:()=>open(r)},
      {label:'模拟此事件',icon:Play,action:()=>{setActive(r.id);startTest(r.plugin,r.event)}},
      {label:'复制为新触发器',icon:CopyPlus,action:()=>open({...r,id:'',name:r.name.slice(0,55)+' 副本',enabled:false})},
      {label:'查看来源插件',icon:Puzzle,separator:true,action:()=>info(plugin(r.plugin))},
      {label:'打开工作流',icon:Workflow,action:()=>monitor.openTool('workflows',r.flow)},
      {label:'打开目标项目',icon:FolderClosed,action:()=>monitor.openProject(r.project)},
      {label:r.enabled?'停用触发器':'启用触发器',icon:Power,separator:true,action:()=>toggleRule(r)},
    ]
  }
  function logActions(log:Receipt):ContextAction[] {
    const p=origin(log)
    const actions:ContextAction[]=[{label:'查看触发结果',icon:History,action:()=>inspect(log)}]
    if(p?.events.includes(log.event))actions.push({label:'用原文重新模拟',icon:Repeat2,action:()=>startTest(p.id,log.event,log)})
    actions.push({label:'复制事件内容',icon:Copy,action:()=>copyText(log.payload)})
    if(p)actions.push({label:'查看来源插件',icon:Puzzle,separator:true,action:()=>info(p)})
    return actions
  }
  function test() {
    if(!payload.trim())return
    const matches=rules.filter(r=>r.plugin===source&&r.event===event).map((r):Match=>{
      const f=flow(r.flow)
      const reason=!selected.enabled?'插件已停用': !r.enabled?'触发器已停用':
        !payload.toLowerCase().includes(r.keyword.toLowerCase())?'内容未包含匹配词':inspectFlow(f,catalog.workers).issues[0]
      const noteId=r.archive&&!reason?crypto.randomUUID():undefined
      if(noteId)memory.save({id:noteId,kind:'参考资料',title:payload.trim().split('\n')[0].slice(0,38),
        scope:r.project,tags:[selected.name,event,f.name],body:payload.trim(),pinned:false,archived:false,date:today()})
      return {rule:r,flowName:f.name,noteId,reason}
    })
    const receipt={id:crypto.randomUUID(),time:new Date().toLocaleString('zh-CN',{hour12:false}),pluginId:selected.id,plugin:selected.name,event,payload,matches}
    saveRecords(old=>[receipt,...old].slice(0,100));inspect(receipt)
  }
  const header=<>
    <div className="mod-head ext-head"><h1>插件</h1><div className="spacer"/>
      {tab==='rules' && <>
        <button className="mod-button" aria-label="模拟事件" onClick={()=>startTest()}><Play size={15}/><span>模拟事件</span></button>
        <button className="mod-button primary" aria-label="新建触发器" onClick={()=>open({...rule,id:'',name:'',keyword:'',enabled:true})}>
          <Plus size={16}/><span>新建触发器</span></button>
      </>}
    </div>
    <div className="mod-rail">
      <div className="switcher" role="group" aria-label="插件功能">
        {(['plugins','rules','history'] as const).map((k,i)=><button key={k} aria-pressed={tab===k}
          onClick={()=>choose(k)}>{['已安装','触发器','触发记录'][i]}</button>)}
      </div>
    </div>
  </>
  const content=<div className="ext-content mod-body">
    {tab==='rules' && <>
      <RouteMap route={[
        {label:'来源插件',value:plugin(rule.plugin).name,icon:plugin(rule.plugin).glyph,click:()=>info(plugin(rule.plugin))},
        {label:'触发事件',value:rule.event,icon:'terminal',click:()=>startTest()},
        {label:'调用工作流',value:flow(rule.flow).name,icon:'orchestrator',click:()=>monitor.openTool('workflows',rule.flow)},
        {label:rule.archive?'目标项目与知识库':'目标项目',value:rule.project,icon:rule.archive?'book':'archive',click:()=>monitor.openProject(rule.project)},
      ]}/>
      <div className="ext-labels"><span>触发器</span><span className="ext-event">事件</span><span className="ext-flow">工作流</span><span className="ext-dest">目标项目</span><span>启用</span></div>
      {rules.map(r=><div className={'ext-rule'+(r.id===rule.id?' current':'')} key={r.id}
        onContextMenu={e=>menuFor(e,ruleActions(r))}>
        <button className="ext-select" aria-pressed={r.id===rule.id} onClick={()=>{setActive(r.id);focus(undefined)}}>
          <span className="ext-name"><Glyph glyph={plugin(r.plugin).glyph}/>
            <span className="mod-row-copy"><b className="truncate">{r.name}</b>
              <small className="truncate">{!plugin(r.plugin).enabled?'来源插件已停用':r.keyword?'包含「'+r.keyword+'」':plugin(r.plugin).name}</small></span>
          </span>
          <span className="ext-event truncate">{r.event}</span>
          <span className="ext-flow truncate">{flow(r.flow).name}</span>
          <span className="ext-dest truncate">{r.project}</span>
        </button>
        <Toggle name={r.name} on={r.enabled} change={()=>toggleRule(r)}/>
        <IconButton size={15} label={'编辑'+r.name} icon={Pencil} onClick={()=>open(r)}/>
      </div>)}
    </>}
    {tab==='plugins' && plugins.map(p=><div key={p.id} className="ext-plugin" onContextMenu={e=>menuFor(e,pluginActions(p))}>
      <button className="mod-row" aria-pressed={p===selected && panel==='plugin'} onClick={()=>info(p)}>
        <Glyph glyph={p.glyph}/><span className="mod-row-copy"><b>{p.name}</b><small className="truncate">{p.description}</small></span>
        <span className="mod-muted">{rules.filter(r=>r.plugin===p.id).length} 个触发器</span><ChevronRight size={14}/>
      </button><Toggle name={p.name} on={p.enabled} change={()=>toggle(p)}/>
    </div>)}
    {tab==='history' && <>
      {records.map(item=><button className="mod-row ext-history" key={item.id} aria-pressed={record?.id===item.id}
        onContextMenu={e=>menuFor(e,logActions(item))} onClick={()=>inspect(item)}>
        <History size={17}/><span className="mod-row-copy"><b className="truncate">{item.plugin} · {item.event}</b>
          <small className="truncate">{item.time}　{item.payload}</small></span>
        <span className="mod-muted">命中 {item.matches.filter(m=>!m.reason).length} 条</span><ChevronRight size={15}/>
      </button>)}
      {!records.length && <div className="mod-empty">暂无触发记录。<button className="mod-button" onClick={()=>startTest()}>
        <Play size={14}/>模拟事件</button></div>}
    </>}
  </div>
  const actions=(page:Detail)=>page.record?logActions(page.record):page.panel==='plugin'?pluginActions(plugin(page.source)):[
    {label:'复制事件内容',icon:Copy,disabled:!page.payload,action:()=>copyText(page.payload)},
    {label:'查看来源插件',icon:Puzzle,action:()=>info(plugin(page.source))},
  ]
  const side=panel&&page&&<section className="mod-side ext-sheet">
    {pages.length>1&&<PageTabs label="插件详情页" tabs={pages.map(p=>({
      id:p.id,icon:p.record?History:p.panel==='test'?Play:Puzzle,
      title:p.record?p.event+' · '+p.record.time.split(' ').at(-1):p.panel==='test'?'模拟 · '+p.event:plugin(p.source).name,
      hint:p.record?p.record.plugin+' · '+p.record.time:plugin(p.source).name,
    }))} active={page.id} select={focus} close={id=>close([id])} closeMany={close}
      reorder={ids=>setPages(ids.map(id=>pages.find(p=>p.id===id)!))}
      menu={id=>actions(pages.find(p=>p.id===id)!)}/>}
    <div className="mod-title" onContextMenu={e=>menuFor(e,actions(page))}>
      <h2>{{test:'模拟事件',plugin:'插件详情',log:'触发结果'}[panel]}</h2>
      <div className="spacer"/><IconButton label="关闭插件详情" icon={X} onClick={()=>focus(undefined)}/></div>
    <div className="mod-scroll ext-detail" key={page.id}>
      {panel==='plugin' && <>
        <div className="ext-icon"><Glyph glyph={selected.glyph}/></div>
        <div className="ext-toggle" onContextMenu={e=>menuFor(e,pluginActions(selected))}><h3>{selected.name}</h3>
          <Toggle name="启用此插件" on={selected.enabled} change={()=>toggle(selected)}/></div>
        <p>{selected.description}</p><h4>访问范围</h4><p>{selected.permission}</p>
        <h4>支持事件</h4>
        {selected.events.map(eventName=><button key={eventName} className="mod-row" onClick={()=>startTest(source,eventName)}
          onContextMenu={e=>menuFor(e,[
            {label:'模拟此事件',icon:Play,action:()=>startTest(source,eventName)},
            {label:'绑定工作流',icon:Plus,action:()=>bind(selected,eventName)},
            {label:'复制事件名称',icon:Copy,action:()=>copyText(eventName)},
          ])}>
          {eventName}<span className="spacer"/><Play size={13}/></button>)}
        <h4>关联触发器</h4>
        {rules.filter(r=>r.plugin===selected.id).map(r=><button key={r.id} className="mod-row"
          onContextMenu={e=>menuFor(e,ruleActions(r))}
          onClick={()=>{setActive(r.id);choose('rules')}}>
          <span className="mod-row-copy"><b className="truncate">{r.name}</b><small>{r.event}</small></span>
          <ChevronRight size={14}/>
        </button>)}
        <button className="mod-button" onClick={()=>bind(selected)}>
          <Plus size={15}/>绑定工作流</button>
      </>}
      {panel==='test' && <form className="mod-form" onSubmit={e=>{e.preventDefault();test()}}>
        <label>插件<select value={source} onChange={e=>{
          const p=plugin(e.target.value);patch({source:p.id,event:p.events[0],payload:p.sample})
        }}>{plugins.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <label>触发事件<select value={event} onChange={e=>patch({event:e.target.value})}>
          {selected.events.map(ev=><option key={ev}>{ev}</option>)}
        </select></label>
        <label>事件内容<textarea rows={6} value={payload} onChange={e=>patch({payload:e.target.value})}/></label>
        <small className="mod-muted">只检查规则与派发路径。启用归档的规则会把原文写入本地知识库。</small>
        <div className="mod-actions"><button className="mod-button primary" disabled={!payload.trim()}>测试触发</button></div>
      </form>}
      {panel==='log' && record && <>
        <h3 onContextMenu={e=>menuFor(e,logActions(record))}>{record.plugin} · {record.event}</h3>
        <small className="mod-muted">{record.time}</small>
        <p onContextMenu={e=>{if(!window.getSelection()?.toString())menuFor(e,logActions(record))}}>{record.payload}</p>
        <h4>匹配规则 {record.matches.length}</h4>
        {!record.matches.length && <p>没有绑定此事件的规则。</p>}
        {record.matches.map(m=><div className="ext-match" key={m.rule.id}
          onContextMenu={e=>{
            if(window.getSelection()?.toString())return
            const list:ContextAction[]=[]
            const current=rules.find(r=>r.id===m.rule.id)
            if(current)list.push({label:'查看当前触发器',icon:ArrowRight,action:()=>{setActive(current.id);choose('rules')}})
            if(m.noteId)list.push({label:'查看知识记录',icon:BookOpen,action:()=>monitor.openTool('knowledge',m.noteId)})
            list.push({label:'打开工作流',icon:Workflow,action:()=>monitor.openTool('workflows',m.rule.flow)})
            list.push({label:'复制规则快照',icon:Copy,action:()=>copyText(JSON.stringify(m.rule,null,2))})
            menuFor(e,list)
          }}>
          <b>{!m.reason&&<Check size={15}/>}{m.rule.name}</b>
          <p>{m.reason || '已模拟派发至'+m.rule.project+'的「'+m.flowName+'」工作流。'}</p>
          {m.noteId && <button className="mod-button" onClick={()=>monitor.openTool('knowledge',m.noteId)}>查看知识记录<ChevronRight size={14}/></button>}
        </div>)}
      </>}
    </div>
  </section>
  return <><Workspace header={header} panels={[{id:'extensions',content}]} companion={side}/>
    {edit && <RuleDialog projects={monitor.projects} rule={edit} catalog={catalog} plugins={plugins} close={()=>open(undefined)}
      save={item=>{
        updateRules(old=>edit.id?old.map(r=>r.id===item.id?item:r):[item,...old])
        setActive(item.id);open(undefined);choose('rules')
      }}/>}</>
}

