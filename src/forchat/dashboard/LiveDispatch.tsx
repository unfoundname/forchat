import {useEffect,useMemo,useRef,useState} from 'react'
import {Activity,CheckCircle2,ChevronDown,ChevronLeft,ChevronRight,CircleAlert,Clock,Columns2,Copy,
  Ellipsis,Files,FolderClosed,FolderOpen,History,LayoutList,MessageSquare,Network,Pause,Play,
  ReceiptText,Search,SlidersHorizontal,X} from 'lucide-react'
import {ProjectLinkProvider} from '../records/ProjectLinks'
import type {HostFile,HostRun,Inventory,Raw,RunView} from '../types'
import {Workspace} from '../../workspace/Workspace'
import {SessionSplit} from './SessionSplit'
import {copyText,menuFor,type ContextAction} from '../../shared/context'
import {IconButton,Menu} from '../../shared/ui'
import {useListSetting,useReadingPosition} from '../../dispatch/listMemory'
import {ExpenseBoard} from '../observations/Charges'
import {LiveGraph} from '../graph/LiveGraph'
import {categories,dispatchRows,filterRows,rowKey,type Category,type DispatchRow} from './rows'
import '../../dispatch/dispatch.css'
import './liveDispatch.css'

type Props={
  notify:(text:string)=>void;openSource:(id:string,source:{sourceFile?:HostFile;sourceDirectory?:string[]})=>void
  data:Inventory;active:boolean;refresh:()=>void;openFolder:()=>void;pageId?:string
  openProject:(pid:string)=>void
  openSession:(pid:string,sid:string,run?:HostRun,view?:RunView)=>void
}
type Layout='both'|'graph'|'list'
const layouts=[
  {id:'both',label:'拓扑与列表',icon:Columns2},
  {id:'graph',label:'仅显示拓扑',icon:Network},
  {id:'list',label:'仅显示列表',icon:LayoutList},
] as const
const pageSize=80

export function LiveDispatch(props:Props) {
  return <Dashboard key={props.pageId} {...props}/>
}

function Dashboard({data:latest,active,openSource,notify,refresh,openProject,openSession,openFolder,pageId}:Props) {
  // Stay in memory only. Back from a discussion should show the same task,
  // project filter and list position, independently in each work tab.
  const prefix='host-dispatch:'+(pageId??'main')+'/'
  const [billing,bill]=useState(false)
  const [layout,arrange]=useListSetting<Layout>(prefix+'layout','both')
  const [selected,select]=useListSetting(prefix+'selection','')
  const [category,filter]=useListSetting<Category>(prefix+'category','all')
  const [scope,choose]=useListSetting(prefix+'scope','')
  const [query,search]=useListSetting(prefix+'query','')
  const [searching,showSearch]=useState(!!query)
  const [offset,skip]=useListSetting(prefix+'offset',0)
  const snapshot=useRef<{key:string;value:Raw}|undefined>(undefined)
  const [paused,freeze]=useState<{data:Inventory;stamp:string;graph?:typeof snapshot.current}>()
  const data=paused?.data??latest
  const projects=data.projects.filter(p=>!p.archived)
  const queue=projects.flatMap(project=>{
    const maintenance=project.raw.maintenance as Raw|undefined
    return Array.isArray(maintenance?.queue)?maintenance.queue.flatMap((item,index)=>{
      const source=project.sessions.find(session=>session.id===item?.source?.sessionId&&!session.archived)
      if(!source||typeof item.id!=='string'||typeof item.title!=='string')return []
      return [{key:project.id+'/'+item.id,label:project.name+' · '+(index+1)+' · '+item.title,
        action:()=>openSession(project.id,source.id)}]
    }):[]
  })
  const rows=useMemo(()=>dispatchRows(data),[data])
  const {counts,items}=useMemo(()=>filterRows(rows,scope,query,category),[rows,scope,query,category])
  const projectName=projects.find(p=>p.id===scope)?.name
  const selectedIndex=items.findIndex(r=>r.key===selected)
  const first=Math.floor(Math.min(selectedIndex<0?offset:selectedIndex,Math.max(0,items.length-1))/pageSize)*pageSize
  const page=items.slice(first,first+pageSize)
  const lastViewed=useRef('')
  const matching=items[selectedIndex]??page[0]
  const current=matching??rows.find(r=>r.key===lastViewed.current&&(!scope||r.project.id===scope))
  useEffect(()=>{if(matching)lastViewed.current=matching.key},[matching?.key])
  useEffect(()=>{
    if(matching&&!selected)select(matching.key)
  },[matching?.key,selected])
  const order=JSON.stringify(page.map(r=>r.key))
  const list=useReadingPosition(prefix+JSON.stringify([scope,category,query,first,layout]),order,current?.key)
  const parts=rows.length>0
  const graph=layout!=='list'
  function toggleObservation() {
    if(paused)return freeze(undefined)
    freeze({data,stamp:new Date().toLocaleTimeString('zh-CN',{hour12:false}),
      graph:snapshot.current?.key===current?.key?snapshot.current:undefined})
  }
  function reset() {select('');skip(0)}
  function clear() {choose('');search('');showSearch(false);filter('all');reset()}
  function closeSearch() {
    showSearch(false);search('')
    if(current)select(current.key)
    else reset()
  }
  function selectRow(key:string) {
    select(key)
    if(layout==='list')arrange('both')
  }
  function move(to:number) {
    if(!items[to])return
    skip(to);select(items[to].key)
  }
  function discuss(row:DispatchRow,view?:RunView) {
    const {source,project,run}=row
    if(!source&&!view)return openProject(project.id)
    openSession(project.id,source?.id??'',run,view)
  }
  function jump(id:string,view:RunView='graph') {
    if(!current)return
    const target=rows.find(r=>r.key===rowKey(current.project.id,id))
    if(view==='delivery'&&target)return discuss(target,view)
    if(!target||!items.includes(target))clear()
    selectRow(rowKey(current.project.id,id))
    if(!target)refresh()
  }
  function options(row:DispatchRow):ContextAction[] {
    const {project,run,source,archive}=row
    return [
      {label:'查看运行拓扑',icon:Network,action:()=>selectRow(row.key)},
      ...(source?[{label:'打开来源会话',icon:MessageSquare,action:()=>discuss(row,'graph')}]:[]),
      ...(archive&&archive!==source?[{label:'打开运行归档会话',icon:History,
        action:()=>openSession(project.id,archive.id,run,'graph')}]:[]),
      {label:'查看交付与证据',icon:Files,action:()=>discuss(row,'delivery')},
      {label:'打开所属项目',icon:FolderOpen,action:()=>openProject(project.id)},
      {label:'复制运行编号',icon:Copy,separator:true,action:()=>void copyText(run.id)},
    ]
  }
  const header=<div className="dispatch-head fc-dispatch-head">
    <h1>全局调度</h1>
    {!!queue.length&&<Menu className="fc-dispatch-project" label="已排队需求" align="left" choices={queue}>
      <Clock size={14}/>待执行 {queue.length}<ChevronDown size={13}/>
    </Menu>}
    {current&&!billing&&<button className="fc-dispatch-project" aria-label={'打开所属项目 '+current.project.name}
      title={current.project.name} onClick={()=>openProject(current.project.id)}>
      <FolderOpen size={15}/><span className="truncate">{current.project.name}</span>
    </button>}
    <div className="spacer"/>
    {!billing&&(data.raw.capabilities as Raw|undefined)?.runDiagnostics===true&&<button className="fc-observe" aria-label="费用统计"
      disabled={!!paused} aria-pressed={billing} onClick={()=>bill(!billing)}><ReceiptText size={14}/>费用统计</button>}
    {parts&&!billing&&<IconButton icon={Search} label="搜索运行任务" size={16} aria-pressed={searching}
      onClick={()=>searching?closeSearch():showSearch(true)}/>}
    {parts&&!billing&&<>
      {paused&&<time aria-label="观察时间">{paused.stamp}</time>}
      <button className="fc-observe" aria-label={paused?'恢复观察':'暂停观察'} aria-pressed={!!paused}
        title={paused?'恢复观察 · 当前画面截至 '+paused.stamp:'暂停本页观察，后台任务继续执行'}
        onClick={toggleObservation}>
        {paused?<Play size={13}/>:<Pause size={13}/>}
        {paused?'已暂停观察':'暂停观察'}
      </button>
    </>}
    {parts&&!billing&&<Menu label="调整工作区" className="icon-button"
      choices={layouts.map(t=>({...t,selected:t.id===layout,action:()=>arrange(t.id)}))}>
      <SlidersHorizontal size={17}/>
    </Menu>}
  </div>
  if(billing)return <Workspace header={header} panels={[{id:'host-list',content:
    <ExpenseBoard active={active} projects={projects} close={()=>bill(false)} open={id=>{
      const target=rows.find(r=>r.run.id===id)
      if(target){bill(false);clear();selectRow(target.key)}
    }}/>}]} />
  if(!parts) {
    return <Workspace header={header} panels={[{id:'host-empty',content:
      <section className="fc-dispatch-empty" aria-label="开始工作">
        <FolderOpen size={31} strokeWidth={1.35}/>
        <h2>{projects.length?'还没有运行任务':'打开项目文件夹'}</h2>
        <p>{projects.length?'进入项目，和 Agent 讨论第一项需求。':'选择一个工作目录，在会话里直接描述需求。'}</p>
        <div>
          {projects.length>0&&<Menu label="选择已有项目" className="fc-open-project" filterLabel="按名称搜索项目"
            choices={projects.map(p=>({key:p.id,label:p.name,action:()=>openProject(p.id)}))}>
            进入项目<ChevronDown size={14}/>
          </Menu>}
          <button className="fc-open-project" onClick={openFolder} aria-label="新建项目并选择工作目录"><FolderOpen size={15}/>新建项目</button>
        </div>
      </section>}]}/>
  }
  const toolbar=<div className="run-toolbar">
    <div className="list-tabs" role="group" aria-label="运行状态">
      {(Object.keys(categories) as Category[]).filter(id=>id!=='review'||data.raw.capabilities&&
        (data.raw.capabilities as Raw).humanReview).map(id=><button key={id} className="list-tab" aria-pressed={category===id}
        onClick={()=>{filter(id);reset()}}>{categories[id]}<span>{counts[id]}</span></button>)}
    </div>
    <div className="spacer"/>
    <Menu className="project-select" label="按项目筛选" filterLabel="查找项目" choices={[
      {label:'全部项目',selected:!scope,action:()=>{choose('');reset()}},
      ...projects.map(p=>({key:p.id,label:p.name,search:p.id,selected:p.id===scope,action:()=>{choose(p.id);reset()}})),
    ]}><FolderClosed size={15}/><span>{scope?projectName??'已移除项目':'全部项目'}</span><ChevronDown size={14}/></Menu>
  </div>
  const searchBox=searching&&<label className="fc-dispatch-search" data-no-context>
    <Search size={15}/>
    <input type="search" value={query} autoFocus aria-label="查找运行" placeholder="项目、会话、工作流或运行编号"
      onChange={e=>{search(e.target.value);reset()}}
      onKeyDown={e=>{
        if(e.nativeEvent.isComposing||e.keyCode===229)return
        if(e.key==='Escape'){e.preventDefault();closeSearch()}
        if(e.key==='Enter'&&matching){e.preventDefault();selectRow(matching.key)}
      }}/>
    <IconButton icon={X} label="关闭运行查找" size={14} onClick={closeSearch}/>
  </label>
  const runList=<section className="run-section fc-dispatch-list" aria-label="任务列表">
    {toolbar}
    {searchBox}
    {page.length?<><div className="run-grid run-labels">
      <span>运行任务</span><span className="col-project">项目</span><span className="col-flow">工作流</span>
      <span className="col-action">主控动态</span><span>状态</span>
    </div>
    <div className="run-items" ref={list}>
      {page.map(row=>{
        const {project,run,group,source,status,workflow,activity}=row
        const Icon=group==='issues'?CircleAlert:run.status==='paused'?Pause:run.status==='running'?Activity:
          run.status==='done'?CheckCircle2:Clock
        const choices=options(row)
        const details=[project.name,run.title,run.id,workflow,status,activity].filter(Boolean).join(' · ')
        return <div key={row.key} className={'run-line'+(row===current?' current':'')} data-reading-key={row.key}
          data-run-id={run.id} data-project-id={project.id} onContextMenu={e=>menuFor(e,choices)}>
          <button className="run-grid run-button" title={details} onClick={()=>row.group==='review'?discuss(row,'delivery'):selectRow(row.key)}
            aria-pressed={row===current}>
            <span className="run-title"><Icon size={16}/><span className="truncate">{run.title}</span></span>
            <span className="col-project truncate">{project.name}</span>
            <span className="col-flow truncate">{workflow||'未记录'}</span>
            <span className="col-action truncate">{activity}</span>
            <span className="truncate">{status}</span>
          </button>
          <div className="run-actions">
            {source&&<IconButton label={'进入会话 '+run.title} icon={MessageSquare} size={15} onClick={()=>discuss(row,'graph')}/>}
            <Menu label={run.title+'选项'} className="icon-button" choices={choices}><Ellipsis size={16}/></Menu>
          </div>
        </div>
      })}
    </div>
    {items.length>pageSize&&<div className="fc-dispatch-pages">
      <span role="status">{first+1}–{first+page.length} / {items.length}</span>
      <IconButton label="上一页运行" icon={ChevronLeft} disabled={!first} onClick={()=>move(first-pageSize)}/>
      <IconButton label="下一页运行" icon={ChevronRight} disabled={first+page.length>=items.length} onClick={()=>move(first+pageSize)}/>
    </div>}</>:<div className="fc-dispatch-missing">没有匹配的运行记录{current&&graph?'，上方保留原运行':''}<button onClick={clear}>清除筛选</button></div>}
  </section>
  return <Workspace header={header} panels={[{id:'dispatch-stack',content:
    <SessionSplit showGraph={graph} showList={layout!=='graph'||searching||!matching} list={runList}>
      {current?<ProjectLinkProvider project={current.project} notify={notify}
        openFile={file=>openSource(current.project.id,{sourceFile:file})}
        openDirectory={parts=>openSource(current.project.id,{sourceDirectory:parts})}>
      <LiveGraph key={current.key} run={current.run} project={current.project}
        active={active&&!paused} refresh={refresh} openRun={jump} discuss={()=>discuss(current,'graph')}
        frozenGraph={paused?.graph?.key===current.key?paused.graph.value:undefined}
        onGraph={(id,value)=>{if(!paused&&id===current.run.id)snapshot.current={key:current.key,value}}}/></ProjectLinkProvider>:
        <div className="live-empty">当前项目没有匹配的运行</div>}
    </SessionSplit>}]} />
}
