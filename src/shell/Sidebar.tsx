import { SettingsContext } from '../shared/settings'
import { useContext, type MouseEvent } from 'react'
import {
  Search, Radar, Inbox, FolderClosed, FolderOpen, Settings2, Clock3, CircleAlert, Pause, MessageSquareReply, CircleStop,
  Moon, Sun, SquarePen, ChevronsDownUp, ChevronsUpDown, ArrowDownAZ, ListFilter, GripVertical,
  ArrowUp, ArrowDown, ArrowUpRight, Copy, Link2, Pin, PinOff, Network, ListOrdered, LayoutPanelTop,
} from 'lucide-react'
import { tools, type Tool } from '../workspace/tools'
import { labels, type Monitor } from '../dispatch/model'
import { FolderPicker } from '../project/FolderPicker'
import type { ConversationStore } from '../session/model'
import { IconButton, Menu } from '../shared/ui'
import { usePreference } from '../shared/preferences'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { useSidebarOrder, type Position } from './useSidebarOrder'

type Props = {
  monitor: Monitor
  store: ConversationStore
  openSearch: () => void
  openSettings: () => void
  dark: boolean
  toggleTheme: () => void
  afterNavigate: () => void
}

const sessionIcons = {review:Inbox,paused:Pause,queued:Clock3,feedback:MessageSquareReply,stopped:CircleStop,failed:CircleAlert}
function arrange(kind:'项目'|'会话',pos:Position):ContextAction[] {
  return [
    {label:(pos.fixed?'取消置顶':'置顶')+kind,icon:pos.fixed?PinOff:Pin,action:pos.toggle,separator:true},
    ...pos.up?[{label:'上移'+kind,icon:ArrowUp,action:pos.up,shortcut:'Alt Up'}]:[],
    ...pos.down?[{label:'下移'+kind,icon:ArrowDown,action:pos.down,shortcut:'Alt Down'}]:[],
  ]
}

function copyLink(hash:string):ContextAction {
  const url=new URL(location.href)
  url.hash=hash
  return {label:'复制链接',icon:Link2,action:()=>void copyText(url.href)}
}

export function Sidebar({ monitor, store, openSearch, openSettings, dark, toggleTheme, afterNavigate }: Props) {
  const {shortcutSearch}=useContext(SettingsContext)
  const [collapsed, setCollapsed] = usePreference<string[]>('collapsed', ['研究笔记'])
  const sort=useSidebarOrder()
  const recent=new Map<string,number>()
  const byRun=new Map(store.records.map(run=>[run.id,run]))
  const byProject=new Map<string,typeof store.list>()
  for(const item of store.list) {
    if(!item.projectId)continue
    const group=byProject.get(item.projectId)??[]
    group.push(item)
    byProject.set(item.projectId,group)
  }
  for(const run of store.records)if(run.projectId&&run.submittedAt&&!recent.has(run.projectId))recent.set(run.projectId,run.submittedAt)
  const projects = store.projects
  const repos=[...store.repositories]
  if(sort.mode==='name')repos.sort((a,b)=>a.project.localeCompare(b.project,'zh'))
  if(sort.mode==='recent')repos.sort((a,b)=>(recent.get(b.id)??0)-(recent.get(a.id)??0))
  const dirs=sort.group('projects',repos)
  const expanded = projects.some(p=>!collapsed.includes(p))
  const open = (id: string) => { monitor.openSession(id); afterNavigate() }
  const start = (project: string) => {
    setCollapsed(collapsed.filter(name => name !== project))
    open(store.create(project))
  }
  const toggleAll=()=>setCollapsed(expanded ? projects : [])
  const sortOptions=[
    { label:'按最近运行排序',icon:ListFilter,selected:sort.mode==='recent',action:()=>sort.sort('recent') },
    { label:'按项目名称排序',icon:ArrowDownAZ,selected:sort.mode==='name',action:()=>sort.sort('name') },
    ...sort.hasCustom?[{label:'按手动顺序排列',icon:ListOrdered,selected:sort.mode==='custom',action:()=>sort.sort('custom')}]:[],
  ]
  function page(destination:Parameters<Monitor['newPage']>[0],go:()=>void,hash:string,extra:ContextAction[]=[]) {
    function newTab() {
      monitor.newPage(destination)
      afterNavigate()
    }
    return {
      onClick:(e:MouseEvent)=>{if(e.ctrlKey||e.metaKey)newTab();else go()},
      onAuxClick:(e:MouseEvent)=>{if(e.button===1){e.preventDefault();newTab()}},
      onMouseDown:(e:MouseEvent)=>{if(e.button===1)e.preventDefault()},
      onContextMenu:(e:MouseEvent)=>menuFor(e,[
        {label:'在新标签页打开',icon:ArrowUpRight,action:newTab},copyLink(hash),...extra,
      ]),
    }
  }
  const grip=<span className="order-grip" aria-hidden="true"><GripVertical size={13}/></span>
  function manage(event:MouseEvent) {
    menuFor(event,[
      {label:expanded?'折叠全部项目':'展开全部项目',action:toggleAll,icon:expanded?ChevronsDownUp:ChevronsUpDown},
      ...sortOptions.filter(o=>!o.selected),
    ])
  }

  return <aside className="sidebar" aria-label="工作区侧栏">
    <nav className="navigation" aria-label="调度">
      <button aria-label="搜索" data-no-context aria-keyshortcuts={shortcutSearch?'Control+k':undefined} onClick={openSearch}><Search/><span>搜索</span>{shortcutSearch&&<kbd>Ctrl K</kbd>}</button>
      <button aria-current={monitor.session || monitor.repo || monitor.tool ? undefined : 'page'}
        {...page({},()=>{monitor.reset();afterNavigate()},'')}>
        <Radar/><span>全局调度</span>
      </button>
      {(Object.keys(tools) as Tool[]).map(key => {
        const { name,icon:Icon }=tools[key]
        return <button key={key} aria-current={key===monitor.tool?'page':undefined}
          {...page({tool:key},()=>{monitor.openTool(key);afterNavigate()},'#'+key)}><Icon/><span>{name}</span></button>
      })}
    </nav>

    <div className="project-heading" onContextMenu={manage}>
      <span>项目</span>
      <div className="spacer"/>
      <FolderPicker store={store} open={open} text="打开文件夹"/>
      <Menu label="项目排序" className="icon-button" align="left" choices={sortOptions}><ListFilter size={16}/></Menu>
      <IconButton icon={expanded ? ChevronsDownUp : ChevronsUpDown} size={15}
        label={expanded ? '折叠全部项目' : '展开全部项目'} onClick={toggleAll}/>
    </div>
    <div className="projects" onContextMenu={manage}>
      {dirs.ordered.map(({id,project:name},index) => {
        const pos=dirs.at(index)
        const closed = collapsed.includes(name)
        const toggle=()=>setCollapsed(closed?collapsed.filter(key=>key!==name):[...collapsed,name])
        const items=sort.group('sessions.'+id,byProject.get(id)??[])
        const FolderIcon = closed ? FolderClosed : FolderOpen
        const desk=monitor.deskHomes.includes(id)
        const actions=page(desk?{workspace:{id,section:'desk'}}:{project:name},()=>{monitor.openProject(name);afterNavigate()},'#project/'+id+(desk?'?section=desk':''),[
          {label:desk?'打开项目概览':'打开工作台',icon:LayoutPanelTop,action:()=>{monitor.browse({id,section:desk?undefined:'desk'});afterNavigate()}},
          {label:'复制项目名称',icon:Copy,action:()=>void copyText(name)},
          {label:'新建会话',icon:SquarePen,action:()=>start(name),separator:true},
          {label:closed?'展开会话':'收起会话',icon:FolderIcon,action:toggle},
          ...arrange('项目',pos),
        ])
        return <section key={id} className="project">
          <div className="folder-line" onContextMenu={actions.onContextMenu}>
            <button className="folder-toggle" aria-expanded={!closed} aria-label={(closed ? '展开' : '收起') + name}
              title={closed ? '展开会话' : '收起会话'} {...pos.bind}
              onAuxClick={actions.onAuxClick} onMouseDown={actions.onMouseDown}
              onClick={e=>e.ctrlKey || e.metaKey ? actions.onClick(e) : toggle()}>
              <FolderIcon size={17}/>
            </button>
            <button className="folder-name" title={'打开项目 ' + name}
              aria-current={monitor.repo?.id===id?'page':undefined}
              {...pos.bind} {...actions}>{grip}<span className="truncate">{name}</span>
              {pos.fixed&&<Pin className="side-pin" size={12}/>}
            </button>
            <IconButton icon={SquarePen} label={'在' + name + '新建会话'} onClick={() => start(name)} size={15}/>
          </div>
          {!closed && items.ordered.map((item,i) => {
            const order=items.at(i)
            const run=byRun.get(item.runIds.at(-1)??'')
            const status=run?.status
            const StateIcon = status && status!=='running' && status!=='done' ? sessionIcons[status] : null
            const actions=page({sessionId:item.id},()=>open(item.id),'#session/'+item.id,[
              {label:'复制会话名称',icon:Copy,action:()=>void copyText(item.title)},
              {label:'打开所属项目',icon:FolderOpen,action:()=>{monitor.openProject(name);afterNavigate()},separator:true},
              ...run?[{label:'查看运行拓扑',icon:Network,action:()=>{monitor.select(run);afterNavigate()}}]:[],
              ...arrange('会话',order),
            ])
            return <button key={item.id} className="project-run"
              title={status ? item.title+' · '+labels[status] : item.title} aria-current={monitor.session === item ? 'page' : undefined}
              {...order.bind} {...actions}>
              {grip}<span className="truncate">{item.title}</span>
              {order.fixed&&<Pin className="side-pin" size={12}/>}
              {status === 'running' && <svg className="side-progress" width="14" height="14" viewBox="0 0 16 16" aria-label="运行中">
                <circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" opacity=".2" strokeWidth="1.9"/>
                <circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" strokeWidth="1.9" strokeDasharray="12 24" strokeLinecap="round"/>
              </svg>}
              {status && StateIcon && <StateIcon size={14} aria-label={labels[status]}/>}
            </button>
          })}
        </section>
      })}
    </div>
    <div className="sidebar-footer" onContextMenu={e=>menuFor(e,[
      {label:'打开设置',icon:Settings2,action:openSettings},
      {label:dark?'切换浅色':'切换深色',icon:dark?Sun:Moon,action:toggleTheme},
    ])}>
      <button className="preferences" onClick={openSettings}><Settings2 size={18}/>设置</button>
      <IconButton icon={dark ? Sun : Moon} label={dark ? '切换浅色' : '切换深色'} onClick={toggleTheme}/>
    </div>
  </aside>
}
