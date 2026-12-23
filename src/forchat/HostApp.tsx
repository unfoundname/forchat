import {DisclosureSummary} from './Disclosure'
import {useEffect,useLayoutEffect,useRef,useState} from 'react'
import {Desktop} from '../shell/Desktop'
import {WorkspacePages} from '../shell/WorkspacePages'
import {ContextMenus} from '../shared/context'
import {Dialog} from '../shared/ui'
import {SettingsContext,defaults,type Density,type Theme} from '../shared/settings'
import {useMedia,usePreference} from '../shared/preferences'
import {HostSearch,HostSidebar} from './HostSidebar'
import {FolderDialog,type FolderRequest} from './FolderDialog'
import {useNavigation} from './navigation'
import {chooseFolder,createSession,openFolder} from './inventory'
import {useInventory} from './useInventory'
import {errorText} from './api'
import type {HostProject} from './types'
import {ProjectDesk} from './ProjectDesk'
import {LiveDispatch} from './dashboard/LiveDispatch'
import {LiveWorkflows} from './workflows/LiveWorkflows'
import {LiveExtras} from './extras/LiveExtras'
import {RuntimeSettings} from './RuntimeSettings'
import {archives,ManageNavigation,type NavigationAction} from './NavigationAction'
import '../workspace/modules.css'
import '../dispatch/dispatch.css'
import '../project/files.css'
import '../shared/settings.css'
import './host.css'

export default function HostApp() {
  const unsavedFiles=useRef(new Map<string,Set<string>>())
  function unsaved(pid:string,file:string,value:boolean){
    const files=unsavedFiles.current.get(pid)??new Set<string>()
    if(value)files.add(file)
    else files.delete(file)
    if(files.size)unsavedFiles.current.set(pid,files)
    else unsavedFiles.current.delete(pid)
  }
  useEffect(()=>{
    function guard(e:BeforeUnloadEvent){
      if(!unsavedFiles.current.size)return
      e.preventDefault()
      e.returnValue=true
    }
    window.addEventListener('beforeunload',guard)
    return ()=>window.removeEventListener('beforeunload',guard)
  },[])
  const inventory=useInventory()
  const {data,problem,refresh,loading}=inventory
  const nav=useNavigation(data)
  const {route}=nav
  const mobile=useMedia('(max-width:800px)')
  const systemDark=useMedia('(prefers-color-scheme:dark)')
  const [theme,setTheme]=usePreference<Theme>('theme','system')
  const [density,setDensity]=usePreference<Density>('density','standard')
  const [folded,setFolded]=usePreference('sidebar-folded',false)
  const [reduce,motion]=usePreference('reduced-motion',false)
  const [drawer,show]=useState(false)
  const [dialog,setDialog]=useState<'search'|'settings'>()
  const [folderRequest,ask]=useState<FolderRequest>()
  const [management,manage]=useState<NavigationAction>()
  const [notice,notify]=useState('')
  const lock=useRef(false)
  const dark=theme==='dark'||(theme==='system'&&systemDark)
  const sidebarOpen=mobile?drawer:!folded
  useLayoutEffect(()=>{
    document.documentElement.dataset.theme=dark?'dark':'light'
    document.documentElement.dataset.density=density
    document.documentElement.dataset.motion=reduce?'reduced':'system'
    document.documentElement.dataset.host='forchat'
  },[dark,density,reduce])
  useEffect(()=>{show(false)},[route,nav.pages.active,mobile])
  useEffect(()=>{
    if(!notice)return
    const timer=window.setTimeout(()=>notify(''),6000)
    return ()=>clearTimeout(timer)
  },[notice])
  useEffect(()=>{
    function shortcut(e:KeyboardEvent){
      if(e.isComposing||e.defaultPrevented||document.querySelector('dialog[open],[role=menu]'))return
      if((e.metaKey||e.ctrlKey)&&(e.key===','||e.key.toLowerCase()==='k')){
        e.preventDefault()
        setDialog(e.key===','?'settings':'search')
      }
      if(e.key==='Escape')show(false)
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[])
  async function run(action:()=>Promise<void>) {
    if(lock.current)return
    lock.current=true
    try {await action()}catch(error){notify(errorText(error))}finally{lock.current=false}
  }
  async function done(pid:string,sid?:string) {
    ask(undefined)
    const loaded=await refresh()
    if(!loaded)return
    if(sid)nav.session(pid,sid)
    else nav.project(pid)
    show(false)
  }
  // Only new sessions opt into the enabled requirement-driven definition.
  // Existing sessions retain their server-side workflow binding.
  const defaultWorkflow=data?.workflows.find(w=>w.enabled&&w.id==='requirement-driven')?.id
  const start=(p:HostProject,created?:(sid:string)=>void)=>void run(async()=>{
    const id=await createSession(p,defaultWorkflow)
    await done(p.id,id)
    created?.(id)
  })
  const folder=(project?:HostProject)=>void run(async()=>{
    if(project?.sourceBound)return openFolder(project.id)
    const path=await chooseFolder()
    if(path)ask({path,project})
  })
  const archived=data&&(data.raw.capabilities as {manageNavigation?:boolean}|undefined)?.manageNavigation?archives(data.projects):[]
  const sidebar=<HostSidebar data={data} nav={nav} start={start} folder={folder} manage={request=>{
    if(!request.session&&request.action==='archive'&&unsavedFiles.current.has(request.project.id)){
      notify('项目有未保存的文件，请先保存或关闭编辑标签。');return
    }
    manage(request)
  }}
    preferences={()=>setDialog('settings')} theme={()=>setTheme(dark?'light':'dark')} dark={dark} find={()=>setDialog('search')}/>
  const projects=data?.projects.filter(p=>!p.archived)??[]
  const project=projects.find(p=>p.id===route.project)
  const local=route.page==='session'||route.page==='project'
  const active=local?'project/'+route.project:'page/'+nav.pages.active
  return <SettingsContext.Provider value={{...defaults,theme,density,reduceMotion:reduce}}>
    <ContextMenus/>
    <Desktop native={window.forchat?.isElectron===true} controls={window.forchat?.windowControls}
      monitor={nav} sidebarOpen={sidebarOpen} sidebar={sidebar}
      compactMenu={mobile&&drawer} onSidebar={()=>mobile?show(!drawer):setFolded(!folded)} back={nav.back} forward={nav.forward}>
      {!data?<main className="workspace"><div className="surface fc-empty" role={problem?'alert':'status'}>
        {problem||'正在读取工作区…'}
        {problem&&<button className="mod-button" disabled={loading} onClick={()=>void refresh()}>重试</button>}
      </div></main>:local&&!project?<main className="workspace"><div className="surface fc-empty" role="alert">
        当前项目不存在、已归档或无权查看。
        <button className="mod-button" onClick={()=>nav.visit({page:'dispatch'})}>返回全局调度</button>
      </div></main>:<WorkspacePages active={active} tabs={[
        ...projects.map(p=>({id:'project/'+p.id})),...nav.pages.tabs.map(t=>({id:'page/'+t.id})),
      ]}>
        {local&&project?<ProjectDesk project={project} workflows={data.workflows} nav={nav} folder={folder}
          start={start} refresh={refresh} notify={notify} unsaved={unsaved}/>:
         route.page==='workflows'?<LiveWorkflows workflows={data.workflows}
           diagnostics={(data.raw.capabilities as {runDiagnostics?:boolean}|undefined)?.runDiagnostics===true}
           openRun={id=>{
             const target=data.projects.find(p=>p.runs.some(r=>r.id===id))
             if(!target||target.archived){notify('此历史运行没有可查看的项目。');return}
             const run=target.runs.find(r=>r.id===id)!
             nav.visit({page:'session',project:target.id,session:run.sourceSessionId,run:id,surface:'graph'})
           }} workflowId={route.workflow} view={route.view} sync={refresh}
           select={(workflow,view)=>nav.visit({page:'workflows',workflow,view})}/>:
         route.page==='plugins'||route.page==='knowledge'?<LiveExtras page={route.page} pluginId={route.plugin} projectId={route.project}
           selectScope={project=>nav.visit({page:'knowledge',project})}
           catalog={(data.raw.capabilities as {pluginCatalog?:boolean}|undefined)?.pluginCatalog===true}
           selectPlugin={plugin=>nav.visit({page:'plugins',plugin})}/>:
         <LiveDispatch data={data} active pageId={nav.pages.active} notify={notify}
           openSource={(project,source)=>nav.visit({page:'session',project,...source})} refresh={refresh} openSession={nav.session} openProject={nav.project} openFolder={()=>folder()}/>}
      </WorkspacePages>}
    </Desktop>
    {folderRequest&&<FolderDialog initial={folderRequest} close={()=>ask(undefined)} done={done} workflowId={defaultWorkflow}/>}
    {management&&<ManageNavigation request={management} dismiss={()=>manage(undefined)} done={()=>{
      const {project,session,action}=management
      manage(undefined)
      if(action==='archive'&&route.project===project.id) {
        if(!session)nav.visit({page:'dispatch'})
        else if(route.session===session.id)nav.project(project.id)
      }
      void refresh()
    }}/>}
    {dialog==='search'&&data&&<HostSearch data={data} nav={nav} close={()=>setDialog(undefined)}/>}
    {dialog==='settings'&&<Dialog label="工作区设置" className="fc-settings" dismiss={()=>setDialog(undefined)}>
      <div>外观<div className="switcher">{(['system','light','dark'] as const).map((t,n)=>
        <button key={t} aria-pressed={theme===t} onClick={()=>setTheme(t)}>{['跟随系统','浅色','深色'][n]}</button>)}</div></div>
      <div>界面密度<div className="switcher">{(['compact','standard','relaxed'] as const).map((t,n)=>
        <button key={t} aria-pressed={density===t} onClick={()=>setDensity(t)}>{['紧凑','标准','宽松'][n]}</button>)}</div></div>
      <div>减少动态效果<button className="mod-button" role="switch" aria-checked={reduce} onClick={()=>motion(!reduce)}>{reduce?'已开启':'已关闭'}</button></div>
      {(data?.raw.capabilities as {settings?:boolean}|undefined)?.settings&&<RuntimeSettings workflows={data?.workflows??[]}/>}
      {!!archived.length&&<details className="fc-archive">
        <DisclosureSummary>已归档　{archived.length}</DisclosureSummary>
        {archived.map(({project,session})=><div key={project.id+'/'+(session?.id??'')}>
          <span className="truncate">{project.name}{session?' / '+session.title:''}</span>
          <button className="mod-button" onClick={()=>{setDialog(undefined);manage({project,session,action:'restore'})}}>恢复</button>
        </div>)}
      </details>}
    </Dialog>}
    {data&&problem&&<div className="persistence-error" role="alert">同步失败，保留上次视图。{problem}
      <button onClick={()=>void refresh()}>重试</button></div>}
    {notice&&<div className="clipboard-notice" role="status">{notice}</div>}
  </SettingsContext.Provider>
}
