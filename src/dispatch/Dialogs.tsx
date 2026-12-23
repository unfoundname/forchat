import { outputNames } from '../files/runFiles'
import type { EntryFocus } from '../session/origins'
import { threadEntries, matchingEntries, entryNames } from '../session/threadEntries'
import { useId, useLayoutEffect, useRef, useState, type MouseEvent } from 'react'
import { ArrowUpRight, Copy, RotateCcw, Search, Keyboard, MessageSquare, Palette, Database, Cpu, Moon, Sun, ChevronLeft, ChevronRight, Monitor as Screen } from 'lucide-react'
import { copyText, menuFor } from '../shared/context'
import { defaults, type Preferences } from '../shared/settings'
import '../shared/settings.css'
import { Dialog,IconButton } from '../shared/ui'
import { tools, workflowViews, type Navigate, type Tool } from '../workspace/tools'
import type { Catalog } from '../studio/catalog'
import type { Memory } from '../knowledge/model'
import type { ConversationStore } from '../session/model'
import type { Monitor } from './model'

function matchingTitle(title:string,terms:string[]) {
  const lower=title.toLowerCase()
  const term=terms.find(t=>t&&lower.includes(t))
  if(!term)return title
  const i=lower.indexOf(term)
  return <>{title.slice(0,i)}<strong>{title.slice(i,i+term.length)}</strong>{title.slice(i+term.length)}</>
}
const resultLimit=40
export function SearchDialog({ choose, close, store, openSession, openProject, openTool, catalog, memory,openView }: {
  openView:(id?:string,section?:'desk'|'artifacts')=>void
  catalog:Catalog; memory:Memory; openTool: Navigate
  choose: Monitor['select']; close: () => void; store: ConversationStore; openSession:(id:string,focus?:EntryFocus) => void; openProject:(name:string) => void
}) {
  const [value, setValue] = useState('')
  const [highlight, setHighlight] = useState('')
  const results = useRef<HTMLDivElement>(null)
  const field = useRef<HTMLInputElement>(null)
  const listId = useId()
  const query = value.trim().toLowerCase()
  const terms=query.split(/\s+/)
  const hit=(...fields:(string|undefined)[])=>{
    const content=fields.join(' ').toLowerCase()
    return terms.every(term=>content.includes(term))
  }
  const conversations = store.list.flatMap(session => {
    const named = hit(session.project,session.title,session.id)
    if(query?!named:session.runIds.length)return []
    return [{ name:session.title, id:'session-' + session.id, detail:session.project + ' / 会话',
      pick:() => openSession(session.id) }]
  })
  const byId=new Map(store.records.map(run=>[run.id,run]))
  const messages=query?store.list.flatMap(session=>{
    const context=session.project+' / '+session.title
    const runs=session.runIds.flatMap(id=>byId.get(id)??[])
    const entries=threadEntries(store.inbox[session.id]??[],runs)
    return matchingEntries(entries,query,context).map(({key,term,title,kind,time,score,order})=>({
      name:title,detail:entryNames[kind]+' · 第 '+order+' 轮',context,score,time:time??0,
      id:'entry/'+session.id+'/'+key,pick:()=>openSession(session.id,{key,term}),
    }))
  }).sort((a,b)=>b.score-a.score||b.time-a.time):[]
  const outputs=query?store.list.flatMap(session=>session.runIds.flatMap((id,i)=>{
    const run=byId.get(id)
    if(!run)return []
    return outputNames(run).flatMap(file=>{
      const filename=file.name.toLowerCase()
      if(!terms.some(t=>filename.includes(t))||!hit(filename,session.project,session.title,id,run.title,file.owner,file.category))return []
      return [{id:'output/'+file.id,name:file.name,detail:file.category+' · 第 '+(i+1)+' 次运行',
        context:[session.project,run.title,file.owner].filter(Boolean).join(' / '),time:run.submittedAt??0,
        pick:()=>openSession(session.id,{key:'reply/'+id,output:{runId:id,fileId:file.id,name:file.name,category:file.category}})}]
    })
  })).sort((a,b)=>b.time-a.time):[]
  const execution = store.records.flatMap(run => {
    const fields=[run.id,run.title,run.project,run.workflow,run.branch,run.workflowVersion]
    const primary = !query||hit(...fields)
    const nodes = query ? run.workers.filter(w => {
      const own=[w.name,w.task,w.id,w.requirementId,w.error,w.action,w.instruction].join(' ').toLowerCase()
      return terms.some(term=>own.includes(term)) && hit(...fields,own)
    }) : []
    return [
      ...(primary ? [{ name:run.title, id:run.id, detail:run.project + ' / 运行', pick:() => choose(run) }] : []),
      ...nodes.map(w => ({ name:w.task, id:run.id + '/' + w.id, detail:[run.project,w.name,run.title].join(' / '),
        context:w.error||(w.action!==w.task?w.action:''), pick:() => choose(run, w.id) })),
    ]
  })
  const projects = query ? store.repositories.filter(repo =>
    hit(repo.project,repo.path)
  ).map(repo => ({
    name:repo.project, detail:'项目概览', id:'project-' + repo.id, pick:() => openProject(repo.project),
  })) : []
  const pages = query ? (Object.keys(tools) as Tool[]).filter(key =>
    hit(tools[key].name,key)
  ).map(key=>({name:tools[key].name,id:key,detail:'工作区',pick:()=>openTool(key)})) : []
  const sections = query ? ([
    {name:workflowViews.workers,id:'workers',detail:'工作流',pick:()=>openTool('workers')},
    {name:workflowViews.compare,id:'compare',detail:'工作流',pick:()=>openTool('compare')},
    {name:'触发器',id:'rules',detail:'插件',pick:()=>openTool('plugins','rules')},
    {name:'异常定位',id:'issues',detail:'全局调度',pick:()=>openView()},
    ...store.repositories.flatMap(repo=>[
      {name:'项目工作台',id:'desk/'+repo.id,detail:repo.project,pick:()=>openView(repo.id,'desk')},
      {name:'并排验收',id:'review/'+repo.id,detail:repo.project,pick:()=>openView(repo.id,'artifacts')},
    ]),
  ]).filter(s=>hit(s.name,s.id,s.detail)) : []
  const definitions = query ? ([
    ...catalog.flows.map(f=>({key:'workflows',id:f.id,name:f.name,info:f.description} as const)),
    ...catalog.workers.map(w=>({key:'workers',id:w.id,name:w.name,info:w.description} as const)),
    ...memory.entries.filter(e=>!e.archived).map(e=>({key:'knowledge',id:e.id,name:e.title,info:e.tags.join(' ')} as const)),
  ]).filter(row=>hit(row.name,row.info))
    .map(row=>({id:row.key+'-'+row.id,name:row.name,detail:row.key==='workers'?workflowViews.workers:tools[row.key].name,pick:()=>openTool(row.key,row.id)})) : []
  const matches = [...pages, ...sections, ...projects, ...messages, ...conversations, ...definitions, ...execution, ...outputs]
    .sort((a,b)=>Number(b.name.toLowerCase()===query)-Number(a.name.toLowerCase()===query))
  const selected = Math.max(0,matches.findIndex(item=>item.id===highlight))
  const offset=Math.floor(selected/resultLimit)*resultLimit
  const shown=matches.slice(offset,offset+resultLimit)
  function jump(index:number) {
    setHighlight(matches[Math.max(0,Math.min(matches.length-1,index))].id)
    field.current?.focus({preventScroll:true})
  }
  useLayoutEffect(()=>{
    results.current?.children[selected-offset]?.scrollIntoView({block:'nearest'})
  },[selected,query,offset])
  function open(item: typeof matches[number]) {
    close()
    item.pick()
  }
  return <Dialog label="搜索" dismiss={close} className="search-dialog">
    <div className="search-input"><Search size={19}/><input ref={field} autoFocus aria-label="搜索内容"
      value={value} placeholder="搜索消息、附件、项目或 Worker，空格组合关键词"
      aria-controls={listId} aria-activedescendant={matches.length?listId+'-'+selected:undefined}
      onChange={e => {setValue(e.target.value);setHighlight('')}} onKeyDown={e => {
        if(!matches.length || e.nativeEvent.isComposing || e.keyCode===229)return
        if(e.key==='ArrowUp'||e.key==='ArrowDown') {
          e.preventDefault()
          const next=(selected+(e.key==='ArrowDown'?1:-1)+matches.length)%matches.length
          setHighlight(matches[next].id)
        }
        if(e.key==='PageUp'||e.key==='PageDown') {
          e.preventDefault()
          jump(selected+(e.key==='PageUp'?-resultLimit:resultLimit))
        }
        if (e.key==='Enter')open(matches[selected])
      }}/></div>
    <div className="search-results" ref={results} id={listId}>
      {shown.map((item,index) => <button key={item.id} id={listId+'-'+(offset+index)} aria-current={offset+index===selected}
        title={item.name+' · '+item.detail} onClick={() => open(item)}>
        <span className="truncate">{matchingTitle(item.name,terms)}
          {'context' in item&&typeof item.context==='string'&&!!item.context&&<span className="result-action truncate">{item.context}</span>}
        </span><span className="spacer"/><small className="truncate">{item.detail}</small><ChevronRight size={14}/>
      </button>)}
      {!matches.length && <p>没有找到匹配的项目或需求，也没有相关消息或附件。</p>}
    </div>
    {matches.length>resultLimit&&<footer className="search-paging">
      <span role="status">{offset+1}–{offset+shown.length} / {matches.length}</span><div className="spacer"/>
      <IconButton label="上一页结果" size={15} icon={ChevronLeft} disabled={!offset} onClick={()=>jump(offset-resultLimit)}/>
      <IconButton label="下一页结果" size={15} icon={ChevronRight} disabled={offset+shown.length>=matches.length} onClick={()=>jump(offset+shown.length)}/>
    </footer>}
  </Dialog>
}

const densities = [
  { key: 'compact', label: '紧凑', gap: 3 },
  { key: 'standard', label: '标准', gap: 5 },
  { key: 'relaxed', label: '宽松', gap: 7 },
] as const
const settingsGroups = {
  外观:['theme','density','listFirst','dots','reduceMotion'],
  会话:['ctrlSend','showPreview','previewZoom'],
  模型:['model'],
  快捷键:['shortcutSearch'],
  本地数据:[],
} as const
export function PreferencesDialog({ value, update, close, openTool }: {
  openTool:Navigate
  value: Preferences; update: (p: Preferences) => void; close: () => void
}) {
  const themes = [
    { label:'跟随系统', key:'system', Icon: Screen },
    { label:'浅色', key:'light', Icon: Sun },
    { label:'深色', key:'dark', Icon: Moon },
  ] as const
  const sections=[
    ['外观',Palette],['会话',MessageSquare],['模型',Cpu],['快捷键',Keyboard],['本地数据',Database],
  ] as const
  const [active,setActive]=useState<keyof typeof settingsGroups>('外观')
  function reset(keys:readonly (keyof Preferences)[],label:string) {
    return { label,icon:RotateCcw,disabled:keys.every(key=>value[key]===defaults[key]),
      action:()=>update({...value,...Object.fromEntries(keys.map(key=>[key,defaults[key]]))}) }
  }
  function setting(key:keyof Preferences,display:string) {
    return (e:MouseEvent)=>menuFor(e,[
      {label:'复制当前值',icon:Copy,action:()=>void copyText(display)},
      reset([key],'恢复此项默认值'),
    ])
  }
  function toggle(key:'reduceMotion'|'showPreview'|'shortcutSearch',name:string) {
    return <div className="setting" onContextMenu={setting(key,value[key]?'开启':'关闭')}>{name}<button role="switch" aria-label={name} aria-checked={value[key]}
      onClick={()=>update({...value,[key]:!value[key]})}><span/></button></div>
  }
  return <Dialog label="工作区设置" dismiss={close} className="settings-dialog">
    <div className="settings-layout">
      <nav className="settings-menu" aria-label="设置类别">
        {sections.map(([label,Icon])=><button key={label} aria-pressed={active===label}
          onContextMenu={e=>menuFor(e,[
            ...(label!==active?[{label:'打开'+label,icon:Icon,action:()=>setActive(label)}]:[]),
            ...(settingsGroups[label].some(key=>value[key]!==defaults[key])?[reset(settingsGroups[label],'恢复本组默认值')]:[]),
          ])}
          onClick={()=>setActive(label)}><Icon size={16}/>{label}</button>)}
      </nav>
      <div className="settings-content">
      {active==='外观' && <>
    <div className="setting" onContextMenu={setting('theme',themes.find(item=>item.key===value.theme)?.label??value.theme)}>
      外观
      <div className="switcher">
        {themes.map(({label,key,Icon}) => <button key={key} aria-pressed={value.theme === key}
          onClick={() => update({ ...value, theme:key })}><Icon size={15}/>{label}</button>)}
      </div>
    </div>
    <div className="setting" onContextMenu={setting('density',densities.find(item=>item.key===value.density)?.label??value.density)}>
      显示密度
      <div className="switcher" role="group" aria-label="显示密度">
        {densities.map(({key,label,gap}) => <button key={key} aria-pressed={value.density === key}
          onClick={() => update({ ...value, density:key })}>
          <svg width="15" height="15" viewBox="0 0 18 18" aria-hidden="true" fill="none"
            stroke="currentColor" strokeWidth="1.5" strokeLinecap="round">
            <path d={`M2 ${9-gap}h14M2 9h14M2 ${9+gap}h14`}/>
          </svg>
          {label}
        </button>)}
      </div>
    </div>
    <div className="setting" onContextMenu={setting('listFirst',value.listFirst?'列表在上':'拓扑在上')}>
      调度面板顺序
      <div className="switcher">
        <button aria-pressed={!value.listFirst} onClick={() => update({ ...value, listFirst:false })}>拓扑在上</button>
        <button aria-pressed={value.listFirst} onClick={() => update({ ...value, listFirst:true })}>列表在上</button>
      </div>
    </div>
    <div className="setting" onContextMenu={setting('dots',value.dots?'开启':'关闭')}>
      画布点阵
      <button role="switch" aria-label="显示画布点阵" aria-checked={value.dots} onClick={() => update({ ...value, dots: !value.dots })}>
        <span/>
      </button>
    </div>
    {toggle('reduceMotion','减少动态效果')}
      </>}
      {active==='会话' && <>
        <div className="setting" onContextMenu={setting('ctrlSend',value.ctrlSend?'Ctrl + Enter':'Enter')}>发送消息
          <div className="switcher">
            <button aria-pressed={!value.ctrlSend} onClick={()=>update({...value,ctrlSend:false})}>Enter</button>
            <button aria-pressed={value.ctrlSend} onClick={()=>update({...value,ctrlSend:true})}>Ctrl + Enter</button>
          </div>
        </div>
        {toggle('showPreview','进入会话时打开交付物')}
        <div className="setting" onContextMenu={setting('previewZoom',value.previewZoom+'%')}>默认预览大小
          <select aria-label="默认预览大小" value={value.previewZoom} onChange={e=>update({...value,previewZoom:+e.target.value})}>
            {[75,90,100,110,125,150].map(n=><option key={n} value={n}>{n}%</option>)}
          </select>
        </div>
        <p>预览选项在下次打开会话时生效。已有草稿和分栏比例将保留。</p>
      </>}
      {active==='模型' && <>
        <div className="setting" onContextMenu={setting('model',value.model)}>新建 Worker 的模型
          <select aria-label="默认模型" value={value.model} onChange={e=>update({...value,model:e.target.value})}>
            {['通用模型','推理模型','轻量模型','视觉模型'].map(name=><option key={name}>{name}</option>)}
          </select>
        </div>
        <p>模型名称用于配置预演。已有 Worker 继续使用各自的模型。</p>
        <button className="mod-button" onClick={()=>{close();openTool('workers')}}>管理 Worker<ArrowUpRight size={15}/></button>
      </>}
      {active==='快捷键' && <>
        {toggle('shortcutSearch','启用全局搜索快捷键')}
        {[[ '全局搜索',value.shortcutSearch?'Ctrl + K':'已停用'],['会话内查找','Ctrl + F'],['工作区设置','Ctrl + ,'],['发送会话消息',value.ctrlSend?'Ctrl + Enter':'Enter'],['输入框换行','Shift + Enter'],['退出放大预览','Esc']].map(([name,keys])=>
          <div key={name} className="setting" onContextMenu={e=>menuFor(e,keys==='已停用'?
            [{label:'启用全局搜索快捷键',icon:Keyboard,action:()=>update({...value,shortcutSearch:true})}]:
            [{label:'复制快捷键',icon:Copy,action:()=>void copyText(keys)}])}>{name}<kbd>{keys}</kbd></div>)}
      </>}
      {active==='本地数据' && <>
        <h3>当前浏览器</h3>
        <p>会话反馈、草稿、工作流、Worker 配置、知识条目和模拟提交都保存在当前浏览器中。离线版与开发站点各自保存。</p>
        <p>本样板使用演示数据。调试不会调用外部模型，插件不会监听系统事件，模拟提交不会写入磁盘仓库。</p>
        <div className="setting">
          <span>仅重置偏好设置</span>
          <button className="mod-button" disabled={Object.keys(defaults).every(k=>value[k as keyof Preferences]===defaults[k as keyof Preferences])}
            onClick={()=>update(defaults)}>恢复默认值</button>
        </div>
      </>}
      </div>
    </div>
  </Dialog>
}
