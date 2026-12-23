import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useState } from 'react'
import { Columns2, LayoutList, Network, Pause, Play, RefreshCw, SlidersHorizontal, X, ScanSearch } from 'lucide-react'
import { useMedia, usePreference } from './shared/preferences'
import { IconButton, Menu } from './shared/ui'
import { ToolsView } from './workspace/ToolsView'
import { EditConflicts } from './shared/EditConflicts'
import { ContextMenus } from './shared/context'
import { useKnowledge } from './knowledge/model'
import { useCatalog } from './studio/catalog'
import { Desktop } from './shell/Desktop'
import { WorkspacePages } from './shell/WorkspacePages'
import { Sidebar } from './shell/Sidebar'
import { Workspace } from './workspace/Workspace'
import { Graph } from './topology/Graph'
import { RunList } from './dispatch/RunList'
import { IncidentList, needsAction } from './dispatch/IncidentList'
import { WorkerInspector } from './dispatch/WorkerInspector'
import { SearchDialog, PreferencesDialog } from './dispatch/Dialogs'
import { defaults, SettingsContext, type Preferences } from './shared/settings'
import { useMonitor } from './dispatch/model'
import { useConversations } from './session/model'
import './dispatch/dispatch.css'
import './workspace/modules.css'

type View = 'both' | 'graph' | 'list'

const Session=lazy(async()=>({default:(await import('./session/Session')).Session}))
const Project=lazy(async()=>({default:(await import('./project/Project')).Project}))

export default function App() {
  const catalog = useCatalog()
  const store = useConversations(catalog)
  const memory = useKnowledge()
  const [paused, setPaused] = useState<Record<string,boolean>>({})
  const monitor = useMonitor(store,paused)
  const pageId=monitor.pageId
  const issues=monitor.issues
  const pending=issues.filter(needsAction)
  const paths=useMemo(()=>monitor.diagnosing?issues.filter(i=>i.run.id===monitor.run.id)
    .flatMap(i=>i.worker?.id??i.run.workers[0]?.id??[]):undefined,[monitor.diagnosing,monitor.run.id,issues])
  const live=!paused[pageId]
  const setLive=(next:boolean)=>setPaused(prev=>({...prev,[pageId]:!next}))
  const narrow = useMedia('(max-width: 800px)')
  const [collapsed, setCollapsed] = usePreference('hide-sidebar', false)
  const [mobileMenu, setMobileMenu] = useState(false)
  useEffect(()=>{if(!narrow)setMobileMenu(false)},[narrow])
  const sidebarOpen = narrow ? mobileMenu : !collapsed
  const [layouts, setLayouts] = useState<Record<string,View>>({})
  const layoutKey=monitor.diagnosing?pageId+'.issues':pageId
  const view=layouts[layoutKey]??'both'
  const setView=(next:View)=>setLayouts(prev=>({...prev,[layoutKey]:next}))
  const [dialog, setDialog] = useState<'search' | 'settings' | undefined>(()=>location.hash==='#settings'?'settings':undefined)
  const [saved, setPrefs] = usePreference<Preferences>('appearance', defaults)
  const prefs = { ...defaults, ...saved }
  const systemDark = useMedia('(prefers-color-scheme: dark)')
  const dark = prefs.theme === 'dark' || prefs.theme === 'system' && systemDark
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    document.documentElement.dataset.density = prefs.density
    document.documentElement.dataset.motion = prefs.reduceMotion ? 'reduced' : 'system'
  }, [dark, prefs.density, prefs.reduceMotion])

  useEffect(() => {
    const openSettings=()=>{ if (location.hash==='#settings') setDialog('settings') }
    window.addEventListener('hashchange',openSettings)
    return ()=>window.removeEventListener('hashchange',openSettings)
  },[])

  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if(e.isComposing||e.keyCode===229||e.defaultPrevented)return
      if (document.querySelector('dialog[open]')) return
      if ((e.ctrlKey || e.metaKey) && e.key === ',') {
        e.preventDefault()
        setDialog('settings')
      }
      if (prefs.shortcutSearch && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setDialog('search')
      }
      if (e.key === 'Escape' && !dialog && !document.querySelector('[role=menu]')) {
        if (mobileMenu) setMobileMenu(false)
        else if (monitor.workspace?.need) monitor.browse({...monitor.workspace,need:undefined})
        else if (monitor.workspace?.file) monitor.browse({...monitor.workspace,file:undefined,
          pane:monitor.workspace.commit ? 'commits' : 'changes',commit:undefined})
        else if (monitor.session || monitor.workspace || monitor.tool) return
        else if (monitor.worker && !document.querySelector('.file-viewer')) monitor.inspect()
        else setView('both')
      }
    }
    document.addEventListener('keydown', shortcut)
    return () => document.removeEventListener('keydown', shortcut)
  }, [monitor, dialog, mobileMenu,prefs.shortcutSearch])

  const header = <div className="dispatch-head">
    <h1>全局调度</h1>
    <div className="spacer"/>
    <button className="incident-toggle" aria-label="异常定位" title={monitor.diagnosing?'返回任务列表':'跨项目定位异常'}
      aria-pressed={monitor.diagnosing} onClick={()=>{
        if(monitor.diagnosing)monitor.closeIssues()
        else {
          setLayouts(prev=>({...prev,[pageId+'.issues']:'both'}))
          const first=pending[0]??issues[0]
          monitor.diagnose(first?.run,first?.worker?.id??first?.run.workers[0].id,first?.id)
        }
      }}>
      <ScanSearch size={16}/><span>{monitor.diagnosing?'返回任务':'异常定位'}</span>{!monitor.diagnosing&&!!pending.length&&<small>{pending.length}</small>}
    </button>
    <button className="live" onClick={() => setLive(!live)} aria-pressed={live}
      title={live ? '暂停刷新，不影响执行' : '恢复实时刷新 · 当前记录截至 '+new Date(monitor.asOf??Date.now()).toLocaleTimeString('zh-CN',{hour12:false})}>
      {live ? <span className="signal"/> : <Pause size={13}/>}
      {live ? '实时更新' : '已暂停更新'}
      {live ? <Pause size={13} className="live-hover"/> : <Play size={13} className="live-hover"/>}
    </button>
    {!live&&<div className="snapshot-actions">
      {monitor.asOf&&<time aria-label="观察时间">{new Date(monitor.asOf).toLocaleTimeString('zh-CN',{hour12:false})}</time>}
      <IconButton label="刷新一次" icon={RefreshCw} size={15} onClick={monitor.refreshOnce}/>
    </div>}
    <Menu label="调整工作区" className="icon-button" choices={[
      { label:'拓扑与列表', selected:view === 'both', icon:Columns2, action: () => setView('both') },
      { label:'仅显示拓扑', selected:view === 'graph', icon:Network, action: () => setView('graph') },
      { label:'仅显示列表', selected:view === 'list', icon:LayoutList, action: () => setView('list') },
      { label:'工作区设置', icon:SlidersHorizontal, action: () => setDialog('settings') },
    ]}><SlidersHorizontal size={17}/></Menu>
  </div>
  // The sample workspace registers two interchangeable panels and one optional inspector.
  const panels = [
    { id: 'graph', content: <Graph monitor={monitor} problemIds={paths} live={live && !prefs.reduceMotion} dots={prefs.dots}
      expanded={view === 'graph'} onExpand={() => setView(view === 'graph' ? 'both' : 'graph')}/> },
    { id: 'list', content: monitor.diagnosing?<IncidentList monitor={monitor} items={issues}/>:<RunList monitor={monitor} live={live} listOnly={view==='list'} focusGraph={() => setView('graph')}/> },
  ].filter(panel => view === 'both' || panel.id === view)
  if (prefs.listFirst) panels.reverse()

  const track: typeof monitor.select = (run, worker) => { monitor.select(run, worker); setView('both') }
  const sidebar = <Sidebar monitor={monitor} store={store} dark={dark}
    toggleTheme={() => setPrefs({ ...prefs, theme: dark ? 'light' : 'dark' })}
    openSearch={() => setDialog('search')} openSettings={() => setDialog('settings')}
    afterNavigate={() => { setMobileMenu(false); if (view === 'graph') setView('both') }}/>
  return <SettingsContext.Provider value={prefs}>
    <ContextMenus/>
    <EditConflicts sessions={store.list}/>
    <Desktop monitor={monitor} sidebar={sidebar} sidebarOpen={sidebarOpen} compactMenu={narrow&&mobileMenu} back={monitor.back} forward={monitor.forward}
      onSidebar={() => narrow ? setMobileMenu(!mobileMenu) : setCollapsed(!collapsed)}>
      <WorkspacePages active={pageId} tabs={monitor.pages.tabs}>
      <Suspense fallback={<Workspace header={null} panels={[]}/>}>
      {monitor.tool ? <ToolsView track={track} memory={memory} catalog={catalog} monitor={monitor} store={store} dots={prefs.dots}/> :
        monitor.repo ? <Project key={monitor.repo.id} store={store} monitor={monitor} memory={memory} track={track}/> :
        monitor.session ?
        <Session key={[monitor.pageId,monitor.session.id,monitor.run.id,monitor.review?.commit,monitor.review?.patch.path,monitor.focusTurnId].join(':')}
          pageId={monitor.pageId} focusTurnId={monitor.focusTurnId} focusEntry={monitor.focusEntry}
          session={monitor.session} store={store} focusId={monitor.run.id}
          citation={monitor.citation} showResult={monitor.showResult} initialParent={monitor.parentId} consumeParent={monitor.consumeParent}
          track={track} openProject={monitor.openProject} review={monitor.review}/> :
        <Workspace header={header} panels={panels}
          companion={monitor.worker && <WorkerInspector monitor={monitor} store={store} key={monitor.run.id+':'+monitor.worker.id}/>}/>
      }
      </Suspense>
      </WorkspacePages>
    </Desktop>
    {monitor.notice&&!store.problem&&<div role="status" className="persistence-error">{monitor.notice}</div>}
    {store.problem && <div className="persistence-error" role="alert">
      {store.problem}<button aria-label="关闭保存提示" onClick={store.dismiss}><X size={15}/></button>
    </div>}
    {dialog === 'search' && <SearchDialog catalog={catalog} memory={memory} store={store} close={() => setDialog(undefined)}
      openView={(id,section)=>{
        if(id&&section)monitor.browse({id,section,compare:section==='artifacts'?'select':undefined})
        else {
          const target=pending[0]??issues[0]
          monitor.diagnose(target?.run,target?.worker?.id??target?.run.workers[0].id,target?.id)
        }
        setMobileMenu(false)
      }}
      openTool={(tool,id)=>{monitor.openTool(tool,id); setMobileMenu(false)}}
      openProject={name => { monitor.openProject(name); setMobileMenu(false) }}
      openSession={(id,focus) => { monitor.openSession(id,undefined,undefined,focus); setMobileMenu(false) }}
      choose={(run, worker) => { monitor.locate(run, worker); setMobileMenu(false); setLayouts(prev=>({...prev,[pageId]:'both'})) }}/>}
    {dialog === 'settings' && <PreferencesDialog openTool={(key,id)=>{monitor.openTool(key,id);setMobileMenu(false)}} value={prefs} update={setPrefs} close={() => setDialog(undefined)}/>}
  </SettingsContext.Provider>
}
