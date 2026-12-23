import {useEffect,useRef,useState,type MouseEvent} from 'react'
import {
  Activity,Archive,ArrowUpRight,BookOpen,Ellipsis,FileCode2,Files,FolderClosed,FolderOpen,FolderPlus,GitBranch,
  Globe2,History,MessageCirclePlus,MessageSquare,MonitorSmartphone,Moon,Network,Pencil,Pin,PinOff,Puzzle,
  Radar,Search,Settings2,SquareTerminal,Sun,Workflow,
} from 'lucide-react'
import {IconButton,Dialog,Menu} from '../shared/ui'
import {menuFor,type ContextAction} from '../shared/context'
import type {HostProject,Inventory} from './types'
import type {Navigation,Route} from './navigation'
import {usePreference} from '../shared/preferences'
import type {NavigationAction} from './NavigationAction'
import {serviceStatus,workerTerminals} from './development/workspace'
import './sidebar.css'

function More({label,choices}:{label:string;choices:ContextAction[]}) {
  return <Menu label={label} className="fc-row-more" choices={choices}><Ellipsis size={17}/></Menu>
}

export function HostSidebar({data,nav,folder,start,preferences,theme,dark,find,manage}:{
  data?:Inventory;nav:Navigation;folder:(p?:HostProject)=>void;start:(p:HostProject)=>void
  preferences:()=>void;dark:boolean;theme:()=>void;find:()=>void
  manage:(request:NavigationAction)=>void
}) {
  const [folded,fold]=usePreference<string[]>('collapsed',[])
  const items=data?.projects.filter(p=>!p.archived).sort((a,b)=>Number(b.raw.pinned===true)-Number(a.raw.pinned===true))??[]
  const route=nav.route
  const current=items.find(p=>p.id===route.project)
  const opened=items.findIndex(p=>!folded.includes(p.id))
  const click=useRef<number|undefined>(undefined)
  const cancel=()=>window.clearTimeout(click.current)
  function expand(id?:string){
    cancel()
    fold(items.filter(p=>p.id!==id).map(p=>p.id))
  }
  useEffect(()=>{
    if(current&&current.id!==items[opened]?.id&&(route.page==='session'||route.page==='project'))expand(current.id)
    return cancel
  },[current?.id,route.page,route.session,nav.pages.active])
  const groups=[['dispatch','全局调度',Radar],['workflows','工作流',Workflow],['knowledge','知识库',BookOpen],['plugins','插件',Puzzle]] as const
  function action(next:Route) {
    return {onClick:(e:MouseEvent)=>nav.visit(next,e.ctrlKey||e.metaKey),
      onAuxClick:(e:MouseEvent)=>{if(e.button===1){e.preventDefault();nav.visit(next,true)}}}
  }
  const chat=<><MessageCirclePlus/><span>新建对话</span></>
  const target=items.length===1?items[0]:opened<0||current?.id===items[opened].id?current:undefined
  return <aside className="sidebar" aria-label="工作区侧栏">
    <nav className="navigation" aria-label="调度">
      {!target&&items.length>1?
        <Menu label="新建对话" align="left" filterLabel="选择项目" choices={items.map(p=>({
          key:p.id,label:p.name,icon:FolderClosed,action:()=>start(p),
        }))}>{chat}</Menu>:
        <button disabled={!data} title={target?'在「'+target.name+'」中新建对话':'新建项目并对话'}
          onClick={()=>target?start(target):folder()}>{chat}</button>}
      <button aria-label="搜索" data-no-context onClick={find}><Search/><span>搜索</span></button>
      {groups.map(([page,name,Icon])=>{
        const next=page==='knowledge'?{page,project:route.project}:{page}
        return <button key={page} aria-current={route.page===page?'page':undefined}
          {...action(next)} onContextMenu={e=>menuFor(e,[{label:'在新标签页打开',icon:ArrowUpRight,action:()=>nav.visit(next,true)}])}>
          <Icon/><span>{name}</span></button>
      })}
      {items.map(p=>{
        const state=p.raw.remoteActivity
        if(!state)return null
        const label=state==='incoming'?'桌面请求':state==='sharing'?'桌面已授权':state==='assisting'?'桌面协助':'本机接收中'
        return <button key={p.id} className="fr-signal" data-pending={state==='incoming'} title={label+' · '+p.name}
          {...action({page:'session',project:p.id,surface:'remote'})}>
          <MonitorSmartphone/><span className="truncate">{label} · {p.name}</span>
        </button>
      })}
    </nav>
    <div className="project-heading">
      <span>项目</span>
      <button className="project-picker" disabled={!data} onClick={()=>folder()}>
        <FolderPlus size={15}/>新建项目</button>
    </div>
    <div className="projects">
      {items.map((p,index)=>{
        const closed=index!==opened
        const status=serviceStatus(p)
        const count=status?.services.length??0
        const activeShells=workerTerminals(p).filter(t=>t.control!=='finished')
        const held=activeShells.find(t=>t.control==='operator'||t.control==='requested')
        const long=status?.services.filter(s=>s.longRunning).length??0
        const hint=(long?'，其中 '+long+' 个已运行至少 '+status?.longMinutes+' 分钟':'')
        const own=route.project===p.id
        const sessions=p.sessions.filter(s=>!s.archived&&!s.archiveOnly)
        const sid=route.session??sessions[0]?.id
        const next:Route={page:'project',project:p.id}
        const open=()=>{expand(p.id);nav.project(p.id)}
        const settings=p.capabilities?.manageNavigation
        const pinned=p.raw.pinned===true
        const choices:ContextAction[]=[
          ...settings?[
            {label:pinned?'取消置顶':'置顶项目',icon:pinned?PinOff:Pin,
              action:()=>manage({project:p,action:pinned?'unpin':'pin'})},
            {label:'本地项目设置',icon:Settings2,action:()=>manage({project:p,action:'rename'})},
          ]:[],
          {label:p.sourceBound?'在资源管理器中打开':'关联文件夹',icon:FolderOpen,action:()=>folder(p)},
          {label:'打开项目',icon:FolderClosed,separator:true,action:open},
          {label:'新建对话',icon:MessageCirclePlus,action:()=>start(p)},
          {label:'在新标签页打开',icon:ArrowUpRight,action:()=>nav.visit(next,true)},
          ...settings?[{label:'归档项目',separator:true,icon:Archive,action:()=>manage({project:p,action:'archive'})}]:[],
        ]
        function toggle(e:MouseEvent) {
          cancel()
          if(e.ctrlKey||e.metaKey){nav.visit(next,true);return}
          if(e.detail>1)return
          const change=()=>expand(closed?p.id:undefined)
          // Closing an earlier group would move this header out from under a double click.
          if(e.detail&&opened>=0&&index>opened)click.current=window.setTimeout(change,320)
          else change()
        }
        return <section key={p.id} className="project">
          <div className="folder-line" onContextMenu={e=>menuFor(e,[
            ...choices,
            ...(p.capabilities?.projectWorkspace?[
              {label:'终端',separator:true,icon:SquareTerminal,action:()=>nav.visit({...next,page:'session',surface:'terminal'})},
              {label:'代码编辑器',icon:FileCode2,action:()=>nav.visit({...next,page:'session',surface:'editor'})},
              {label:'Git 管理',icon:GitBranch,action:()=>nav.visit({...next,page:'session',surface:'git'})},
              {label:'后台进程',icon:Activity,action:()=>nav.visit({...next,page:'session',surface:'processes'})},
            ]:[]),
            {label:'项目版本',icon:History,action:()=>nav.visit({...next,page:'session',surface:'versions'})},
            {label:'浏览器',icon:Globe2,action:()=>nav.visit({...next,page:'session',surface:'browser'})},
            {label:'远程部署与协助',icon:MonitorSmartphone,action:()=>nav.visit({...next,page:'session',surface:'remote'})},
            {label:'项目知识库',icon:BookOpen,action:()=>nav.visit({page:'knowledge',project:p.id})},
          ])}>
            <button className="folder-name" aria-label={p.name} title={p.name+' · 单击展开或收起，双击打开项目'}
              aria-current={own&&route.page==='project'?'page':undefined} aria-expanded={!closed}
              onAuxClick={action(next).onAuxClick} onClick={toggle} onDoubleClick={e=>{if(!e.ctrlKey&&!e.metaKey)open()}}
              onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();if(e.ctrlKey||e.metaKey)nav.visit(next,true);else open()}}}>
              {closed?<FolderClosed size={17}/>:<FolderOpen size={17}/>}
              <span className="truncate">{p.name}</span>{pinned&&<Pin size={12} aria-label="已置顶"/>}
            </button>
            {!!activeShells.length&&<button className="fc-worker-shell-count" data-held={!!held}
              title={held?'返回接管的终端 · '+held.name:'查看 Worker 终端'}
              aria-label={p.name+' · '+activeShells.length+' 个 Worker 终端'}
              {...action({...next,page:'session',session:own?route.session:undefined,surface:'terminal',terminal:(held??activeShells[0]).id})}>
              <SquareTerminal size={15}/>{activeShells.length}</button>}
            {(count>0||status?.error)&&<button className="fc-service-count" data-warning={!!status?.error||long>0}
              title={status?.error||('查看 '+p.name+' 的 '+count+' 个服务'+hint)}
              aria-label={p.name+' · '+count+' 个服务'+hint} {...action({...next,page:'session',surface:'processes'})}>
              <Activity size={14}/>{status?.error?'!':count}</button>}
            <More label={'项目操作 · '+p.name} choices={choices}/>
          </div>
          {!closed&&sessions.map(s=>{
            const destination:Route={page:'session',project:p.id,session:s.id}
            const run=p.runs.find(r=>(r.sourceSessionId??r.sessionId)===s.id)
            const actions:ContextAction[]=[
              ...settings?[{label:'编辑',icon:Pencil,action:()=>manage({project:p,session:s,action:'rename'})}]:[],
              {label:'在新标签页打开',icon:ArrowUpRight,action:()=>nav.visit(destination,true)},
              {label:'打开所属项目',icon:FolderOpen,action:open},
              ...run?[{label:'查看运行拓扑',icon:Network,action:()=>nav.session(p.id,s.id,run,'graph')},
                {label:'查看交付证据',icon:Files,action:()=>nav.session(p.id,s.id,run,'delivery')}]:[],
              ...settings?[{label:'归档会话',separator:true,icon:Archive,action:()=>manage({project:p,session:s,action:'archive'})}]:[],
            ]
            return <div className="fc-session-row" key={s.id} onContextMenu={e=>menuFor(e,actions)}>
              <button className="project-run" title={s.title} aria-label={s.title}
                aria-current={own&&route.page==='session'&&s.id===sid?'page':undefined} {...action(destination)}>
                <span className="truncate">{s.title}</span>
                {run?.status==='running'&&<span className="signal" title="运行中"/>}
              </button>
              <More label={'会话操作 · '+s.title} choices={actions}/>
            </div>
          })}
        </section>
      })}
    </div>
    <div className="sidebar-footer">
      <button className="preferences" onClick={preferences}><Settings2 size={17}/>设置</button>
      <IconButton icon={dark?Sun:Moon} label={dark?'切换浅色':'切换深色'} onClick={theme}/>
    </div>
  </aside>
}

export function HostSearch({data,nav,close}:{data:Inventory;nav:Navigation;close:()=>void}) {
  const [query,write]=useState('')
  const tokens=query.trim().toLowerCase().split(/\s+/)
  const rows=data.projects.filter(p=>!p.archived).flatMap(p=>[
    {name:p.name,detail:'项目',icon:FolderOpen,go:()=>nav.project(p.id)},
    ...p.sessions.filter(s=>!s.archived&&!s.archiveOnly).map(s=>({name:s.title,detail:p.name+' / 会话',icon:MessageSquare,go:()=>nav.session(p.id,s.id)})),
    ...p.runs.map(r=>({name:r.title,detail:p.name+' / '+r.id,icon:Network,go:()=>nav.session(p.id,r.sourceSessionId??r.sessionId??'',r,'graph')})),
  ]).concat(data.workflows.map(w=>({name:w.name,detail:w.id,icon:Workflow,go:()=>nav.visit({page:'workflows',workflow:w.id})})))
    .filter(item=>tokens.every(t=>(item.name+' '+item.detail).toLowerCase().includes(t)))
  function jump(n:number) {if(rows[n]){close();rows[n].go()}}
  return <Dialog label="搜索" className="search-dialog" dismiss={close}>
    <div className="search-input"><Search size={17}/><input aria-label="搜索内容" placeholder="项目、会话、运行或工作流" value={query}
      onChange={e=>write(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing)jump(0)}}/></div>
    <div className="search-results">{rows.map(({name,detail,icon:Icon},n)=><button key={n} onClick={()=>jump(n)}>
      <Icon size={15}/><span className="truncate">{name}</span><span className="spacer"/><small className="truncate">{detail}</small>
    </button>)}
    {!rows.length&&<p>没有找到匹配结果</p>}</div>
  </Dialog>
}
