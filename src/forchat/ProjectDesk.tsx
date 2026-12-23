import {lazy,Suspense,useEffect,useLayoutEffect,useRef,useState} from 'react'
import {Activity,FileCode2,SquareTerminal} from 'lucide-react'
import {ChevronRight,FileText,Files,FolderOpen,GitBranch,Globe2,History,ListChecks,Maximize2,MessageCircle,MessageSquare,Minimize2,MonitorSmartphone,Network,PanelRightClose,PanelRightOpen,PanelsTopLeft,MessageCirclePlus,X} from 'lucide-react'
import {Workspace} from '../workspace/Workspace'
import {WorkspacePages} from '../shell/WorkspacePages'
import {LivePage} from '../shared/LivePage'
import {PageTabs} from '../shared/PageTabs'
import {Dialog,IconButton} from '../shared/ui'
import {ProjectBrowser} from './browser/ProjectBrowser'
import {ConsolePanel} from './development/Console'
import {Services} from './development/Services'
import {errorText,get,segment} from './api'
import {serviceStatus,workerSpaces,workspaceURL} from './development/workspace'
import {WorktreeBar,isTool,type DevelopmentTool} from './development/WorktreeBar'
import {WorkerBrowser} from './browser/WorkerBrowser'
import {GitWorkspace} from './development/GitWorkspace'
import type {ElementReference} from '../files/elementProbe'
import {usePreference} from '../shared/preferences'
import {menuFor,copyText} from '../shared/context'
import {LiveGraph} from './graph/LiveGraph'
import {statusName} from './graph/projection'
import {LiveChat} from './chat/LiveChat'
import {LiveDelivery} from './delivery/LiveDelivery'
import {RemoteProject} from './remote/RemoteProject'
import {Repository} from './records/Repository'
import {ProjectLinkProvider} from './records/ProjectLinks'
import {ProjectRecords} from './records/ProjectRecords'
import {HostFileView} from './HostFileView'
import type {Navigation} from './navigation'
import type {ChatProps,HostProject,HostRun,HostWorkflow,HostFile,RunView} from './types'
import '../session/previewDesk.css'

const CodeEditor=lazy(()=>import('./development/CodeEditor'))
const icons={home:PanelsTopLeft,files:FolderOpen,graph:Network,file:FileText,delivery:Files,versions:History,requirements:ListChecks,git:GitBranch,remote:MonitorSmartphone,browser:Globe2,
  terminal:SquareTerminal,processes:Activity,editor:FileCode2}
const labels={home:'新标签页',files:'项目文件',graph:'拓扑',file:'文件',delivery:'交付证据',versions:'项目版本',requirements:'需求树',git:'Git 记录',remote:'远程',browser:'浏览器',
  terminal:'终端',processes:'后台进程',editor:'代码编辑器'}
type Kind=keyof typeof icons
type Tab={id:string;kind:Kind;scope?:string;run?:string;file?:HostFile;path?:string;line?:number;address?:string}
type Props={project:HostProject;workflows:HostWorkflow[];nav:Navigation;refresh:()=>void
  unsaved:(project:string,file:string,value:boolean)=>void
  folder:(p:HostProject)=>void;start:(p:HostProject,created?:(sid:string)=>void)=>void;notify:(text:string)=>void}
type Selection=NonNullable<ChatProps['citation']>&{sid:string}
const page=(kind:Kind,run?:string,file?:HostFile):Tab=>({id:JSON.stringify([kind,run,file?.id]),kind,run,file})

const development=(tab:Tab)=>isTool(tab.kind)||tab.kind==='files'||!!tab.file?.url.includes('/repository-file?')
function scoped(tab:Tab,scope:string) {
  if(!development(tab)||tab.scope!==undefined)return tab
  return {...tab,scope,id:scope?scope+'/'+tab.id:tab.id}
}
const editing=(path:string,line?:number):Tab=>({...page('editor'),id:JSON.stringify(['editor',path]),path,line})

function Catalog({project,open,discuss}:{project:HostProject;open:(tab:Tab)=>void;discuss:(run:HostRun)=>void}) {
  const runs=project.runs
  return <div className="desk-start" data-scroll>
    <div className="desk-catalog">
      <h3>{project.name}</h3>
      {(project.capabilities?.projectWorkspace?
        ['requirements','files','editor','terminal','processes','git','browser','versions','remote'] as const:
        ['requirements','files','browser','versions','git','remote'] as const).map(k=>{
        const Icon=icons[k]
        return <button key={k} onClick={()=>open(page(k))}><Icon size={16}/>{k==='git'&&project.capabilities?.projectWorkspace?'Git 管理':labels[k]}</button>
      })}
      <h3>项目运行</h3>
      {runs.map(run=><div key={run.id} className="fc-launch-row" onContextMenu={e=>menuFor(e,[
        {label:'运行拓扑',icon:Network,action:()=>open(page('graph',run.id))},
        {label:'查看交付与证据',icon:Files,action:()=>open(page('delivery',run.id))},
        {label:'打开来源会话',icon:MessageSquare,action:()=>discuss(run)},
        {label:'复制运行编号',action:()=>copyText(run.id)},
      ])}>
        <button title={run.id} onClick={()=>open(page('graph',run.id))}><Network size={15}/>
          <span className="truncate">{run.title}</span><small>{statusName(run.status)}</small></button>
        <IconButton label={'查看交付 '+run.title} icon={Files} size={15} onClick={()=>open(page('delivery',run.id))}/>
      </div>)}
      {!runs.length&&<p>此项目尚无运行记录</p>}
    </div>
  </div>
}

// A project owns one live desk. Changing the conversation only swaps the left
// panel. Hidden conversations keep their in-memory editors, not a storage copy.
export function ProjectDesk({project,workflows,nav,refresh,folder,start,notify,unsaved}:Props) {
  const route=nav.route
  const sessions=project.sessions.filter(s=>!s.archived&&!s.archiveOnly)
  const selected=project.runs.find(r=>r.id===route.run)
  const owner=selected?.sourceSessionId??selected?.sessionId
  const sid=route.session??owner
  const session=route.page==='project'?undefined:sid?sessions.find(s=>s.id===sid):sessions[0]
  const [width,resize]=usePreference('project-split.'+project.id,49)
  const [allItems,setItems]=useState<Tab[]>([])
  const spaces=workerSpaces(project)
  const [scope,focus]=useState('')
  const [missing,unavailable]=useState<string>()
  const [pending,waitForTree]=useState<{run:string;worker:string;delivery?:number}>()
  const current=spaces.find(s=>s.id===scope)
  const items=allItems.filter(t=>t.scope===undefined||t.scope===scope)
  const lastEditor=useRef(new Map<string,string>())
  const [active,activate]=useState('')
  const [closed,remember]=useState<Tab[]>([])
  const [expanded,grow]=useState(false)
  const [collapsed,collapse]=useState(false)
  const [floating,talk]=useState(false)
  const [citation,cite]=useState<Selection>()
  const [recipient,chooseRecipient]=useState<Omit<Selection,'sid'>>()
  const tools=project.capabilities?.projectWorkspace===true
  const [dirty,mark]=useState<string[]>([])
  const [discard,askClose]=useState<string[]>()
  const [updated,update]=useState(0)
  const [terminal,focusTerminal]=useState<{id:string;tick:string}>()
  const [job,focusJob]=useState<{id:string;tick:string}>()
  const currentTab=items.find(t=>t.id===active)
  const unsavedScopes=new Set(allItems.filter(t=>dirty.includes(t.id)).map(t=>t.scope??''))
  const changed=()=>update(n=>n+1)
  function changeEditor(id:string,value:boolean){
    unsaved(project.id,id,value)
    mark(rows=>rows.includes(id)===value?rows:value?[...rows,id]:rows.filter(row=>row!==id))
  }
  const hidden=collapsed||!items.length
  const lastRoute=useRef<typeof route|undefined>(undefined)
  const runs=new Map(project.runs.map(run=>[run.id,run]))
  const targetRun=runs.get((route.worker&&route!==lastRoute.current?route.run:currentTab?.run)??route.run??project.activeRunId??project.acceptedRunId??project.runs[0]?.id)
  const canRestore=project.sourceBound&&project.capabilities?.workerSpaces===true&&targetRun&&missing!==targetRun.id&&
    ['done','failed','partial','interrupted','stopped','cancelled'].includes(targetRun.status)&&
    !spaces.some(w=>w.run===targetRun.id)
  useEffect(()=>{
    if(!canRestore||!targetRun)return
    const request=new AbortController()
    get(workspaceURL(project.id)+'spaces?runId='+segment(targetRun.id),request.signal).then(result=>{
      if(request.signal.aborted)return
      if(!result.restored)unavailable(targetRun.id)
      refresh()
    }).catch(e=>{
      if(request.signal.aborted)return
      unavailable(targetRun.id)
      if(route.worker)notify(errorText(e))
    })
    return ()=>request.abort()
  },[canRestore,targetRun?.id,project.id])
  useEffect(()=>{
    if(!pending||currentTab?.kind!=='graph'||pending.run!==currentTab.run)return
    const match=spaces.find(w=>w.current&&w.run===pending.run&&w.worker===pending.worker&&
      (!pending.delivery||w.delivery===pending.delivery))
    if(match){focus(match.id);waitForTree(undefined)}
  },[pending,currentTab,spaces])
  function name(item:Tab) {
    if(item.path)return (dirty.includes(item.id)?'• ':'')+item.path.split('/').at(-1)
    if(item.address)return new URL(item.address).host
    if(item.kind==='git'&&tools)return 'Git 管理'
    return item.file?.title||(item.run?labels[item.kind]+' · '+(runs.get(item.run)?.title??item.run):labels[item.kind])
  }
  function select(id:string){
    const chosen=allItems.find(tab=>tab.id===id)
    if(chosen?.kind==='editor'&&chosen.path)lastEditor.current.set(chosen.scope??'',id)
    activate(id);collapse(false)
  }
  function maximize(next:boolean){grow(next);talk(false)}
  function toggle(){maximize(false);if(!items.length)open(page('home'));else collapse(!collapsed)}
  function open(input:Tab,key=scope) {
    const tab=scoped(input,key)
    if(tab.kind==='editor'&&tab.path)lastEditor.current.set(key,tab.id)
    setItems(old=>{
      if(old.some(t=>t.id===tab.id))return tab.file?.reveal||tab.line?old.map(t=>t.id===tab.id?tab:t):old
      if(tab.kind!=='home'&&old.some(t=>t.id===active&&t.kind==='home'))
        return old.map(t=>t.id===active?tab:t)
      return [...old,tab]
    })
    remember(old=>old.filter(t=>t.id!==tab.id))
    select(tab.id)
  }
  function closeMany(ids:string[],confirmed=false) {
    if(!confirmed&&ids.some(id=>dirty.includes(id))){askClose(ids);return}
    for(const id of ids)if(dirty.includes(id))changeEditor(id,false)
    const keep=items.filter(t=>!ids.includes(t.id))
    remember(old=>[...items.filter(t=>ids.includes(t.id)),...old].slice(0,8))
    setItems(old=>old.filter(t=>!ids.includes(t.id)))
    if(ids.includes(active))activate((keep[items.findIndex(t=>t.id===active)]??keep.at(-1))?.id??'')
    if(!keep.length)maximize(false)
  }
  const close=(id:string)=>closeMany([id])
  const openRun=(id:string,view:RunView='graph')=>open(page(view,id))
  const openFile=(file:HostFile,inProject=false)=>{
    if(inProject)focus('')
    open(page('file',undefined,file),inProject?'':scope)
  }
  const editFile=(path:string,line?:number)=>open(editing(path,line))
  const browse=(address:string)=>open({...page('browser'),id:JSON.stringify(['browser',address]),address})
  function openTool(kind:DevelopmentTool,key=scope){
    if(kind==='editor'){
      const saved=allItems.find(t=>t.id===lastEditor.current.get(key))
      const file=spaces.find(w=>w.id===key)?.lastFile
      if(saved||file){open(saved??editing(file!),key);return}
    }
    open(page(kind),key)
  }
  function changeScope(key='',kind?:DevelopmentTool){
    waitForTree(undefined)
    focus(key)
    const view=kind??(currentTab&&isTool(currentTab.kind)?currentTab.kind:undefined)
    if(view)openTool(view,key)
    else if(currentTab?.kind==='files'||currentTab?.file)open(page('files'),key)
    else openTool('terminal',key)
  }
  function workflowTools(kind:'terminal'|'processes',id?:string){
    if(id&&spaces.some(w=>w.id===id)){changeScope(id,kind);return}
    if(id){
      (kind==='terminal'?focusTerminal:focusJob)({id,tick:crypto.randomUUID()})
      focus('');open(page(kind),'')
    }else open(page(kind))
  }
  useEffect(()=>{
    if(!tools)return
    function openConsole(e:KeyboardEvent){
      if(e.ctrlKey&&e.code==='Backquote'&&!e.isComposing&&!document.querySelector('dialog[open]')){
        e.preventDefault();open(page('terminal'))
      }
    }
    window.addEventListener('keydown',openConsole)
    return ()=>window.removeEventListener('keydown',openConsole)
  },[tools,active,scope])
  const [directory,locate]=useState<{scope:string;parts:string[]}>()
  function openDirectory(parts:string[],inProject=false){
    if(inProject)focus('')
    const key=inProject?'':scope
    locate({scope:key,parts});open(page('files'),key)
  }
  function discuss(run:HostRun) {
    const id=run.sourceSessionId??run.sessionId
    if(!id||!sessions.some(s=>s.id===id))return notify('没有可打开的来源会话。请在项目记录中查看原运行。')
    maximize(false)
    nav.session(project.id,id,run,'graph')
  }
  function feedback(runId:string,text:string,element?:ElementReference,parentWork?:Selection['parentWork']) {
    const target={runId,text,token:crypto.randomUUID(),parentWork,element}
    if(!session){
      if(element){chooseRecipient(target);return}
      return notify('请先打开要接收这条意见的项目会话。')
    }
    cite({sid:session.id,...target})
    if(expanded)talk(true)
  }
  function sendTo(id:string,created=false){
    if(!recipient)return
    cite({sid:id,...recipient})
    chooseRecipient(undefined)
    if(!created)nav.session(project.id,id)
    if(expanded)talk(true)
  }
  useLayoutEffect(()=>{
    if(route===lastRoute.current)return
    if(route.run&&route.worker&&selected){
      const match=spaces.find(w=>w.current&&w.run===route.run&&w.worker===route.worker)
      if(!match&&(canRestore||project.activeRunId===selected.id))return
      lastRoute.current=route
      if(!match){notify('该 Worker 的工作区已不可用。');return}
      changeScope(match.id,route.surface&&isTool(route.surface)?route.surface:undefined)
      return
    }
    lastRoute.current=route
    if(route.run&&!selected){notify('当前项目没有这次运行，未打开其他运行。');return}
    if(route.sourceFile){focus('');open(page('file',undefined,route.sourceFile),'');return}
    if(route.sourceDirectory){focus('');locate({scope:'',parts:route.sourceDirectory});open(page('files'),'');return}
    if(route.surface==='terminal'&&route.terminal)workflowTools('terminal',route.terminal)
    else if(route.surface==='versions'||route.surface==='requirements'||route.surface==='git'||route.surface==='files'||route.surface==='remote'||route.surface==='browser'||
       route.surface==='terminal'||route.surface==='processes'||route.surface==='editor')open(page(route.surface))
    else if(route.surface==='delivery'&&!route.run)open(page('versions'))
    else if(route.run)openRun(route.run,route.surface??'graph')
  },[route,spaces,canRestore])
  const catalog=<Catalog project={project} open={open} discuss={discuss}/>
  const overview=<section className="fc-project">
    <div className="session-head"><FolderOpen size={17}/><h1 className="truncate">{project.name}</h1>
      <div className="spacer"/>
      <button className="mod-button fc-new-dialogue" onClick={()=>start(project)}><MessageCirclePlus size={16}/>新建对话</button>
      {hidden&&<IconButton icon={PanelRightOpen} label="展开项目工作区" onClick={toggle}/>}
    </div>
    {sid&&!session&&route.page==='session'&&<p role="alert">来源会话不在当前项目的可用会话中。</p>}
    <div className="fc-session-list">{sessions.map(s=><button key={s.id} onClick={()=>nav.session(project.id,s.id)}>
      <MessageSquare size={15}/><span className="truncate">{s.title}</span><ChevronRight size={14}/></button>)}</div>
    {catalog}
  </section>
  const left=<WorkspacePages active={session?.id??'@overview'} tabs={[{id:'@overview'},...sessions]}>
    {session?<LiveChat project={project} session={session} workflows={workflows} active refresh={refresh}
      openRun={openRun} openFile={openFile} openProject={()=>nav.project(project.id)}
      focusMessageId={route.message} workspaceOpen={!hidden} toggleWorkspace={toggle}
      citation={citation?.sid===session.id?citation:undefined} consumeCitation={()=>cite(undefined)}/>:overview}
  </WorkspacePages>
  return <div className="fc-project-desk" data-shared-project={project.id} data-expanded={expanded} data-talking={floating}
    onPointerDown={e=>{if(floating&&e.target instanceof Element&&e.target.closest('.fc-browser-cover'))talk(false)}}>
    <ProjectLinkProvider project={project} space={current} openFile={openFile} openDirectory={openDirectory} notify={notify}>
    <Workspace split="preview" sizing={{ratio:width,initial:49,change:resize}} companionHidden={hidden}
      header={null} panels={[{id:'chat',content:left}]}
      companion={!!items.length&&<div className="preview-desk" data-expanded={expanded} data-multiple>
        <div className="desk-tabs">
          <PageTabs label="预览标签页" active={active} tabs={items.map(t=>({id:t.id,title:name(t),icon:icons[t.kind]}))}
            select={select} close={close} closeMany={closeMany} add={()=>open(page('home'))} addLabel="新建预览标签页"
            menu={id=>[{label:'复制标题',action:()=>copyText(name(items.find(t=>t.id===id)!))},
              {label:expanded?'还原预览':'放大预览',action:()=>{select(id);maximize(!expanded)}}]}
            reopen={closed.some(t=>t.scope===undefined||t.scope===scope)?()=>open(closed.find(t=>t.scope===undefined||t.scope===scope)!):undefined}
            reorder={ids=>setItems(prev=>{
              const ordered=ids.flatMap(id=>prev.find(t=>t.id===id)??[])
              return prev.map(t=>ids.includes(t.id)?ordered.shift()!:t)
            })}/>
          {!spaces.length&&active!==page('browser').id&&<IconButton label="打开浏览器" icon={Globe2} size={15} onClick={()=>open(page('browser'))}/>}
          {tools&&!spaces.length&&active!==page('terminal').id&&<IconButton label="打开终端" icon={SquareTerminal} size={16} onClick={()=>open(page('terminal'))}/>}
          <IconButton label={expanded?'还原预览':'放大预览'} icon={expanded?Minimize2:Maximize2} size={15} onClick={()=>maximize(!expanded)}/>
          <IconButton label="收起预览区" icon={PanelRightClose} size={15} onClick={toggle}/>
        </div>
        {tools&&(!!spaces.length||!!scope)&&<WorktreeBar rows={spaces} active={currentTab?.kind??''} selected={scope||undefined}
          dirty={unsavedScopes} change={id=>changeScope(id)} open={kind=>openTool(kind)}/>}
        {current&&!current.canWrite&&['files','editor','git'].includes(currentTab?.kind??'')&&
          <div className="fc-desk-readonly"><span>只读 · {current.control==='finished'?'本轮已结束':current.control==='requested'?'等待交接':'Worker 工作区'}</span>
            {current.canTakeOver&&<button className="mod-button" onClick={()=>openTool('terminal')}>前往终端接管</button>}</div>}
        {allItems.map(item=>{
          const visible=item.id===active&&!hidden&&(item.scope===undefined||item.scope===scope)
          const space=item.scope?spaces.find(w=>w.id===item.scope):undefined
          const run=item.run?runs.get(item.run):undefined
          return <LivePage key={item.id} active={visible}>
            {item.scope&&(!space||!space.current)&&item.kind!=='terminal'?
              <div className="dev-empty" role="status">此轮工作树已失效，请重新选择工作区。</div>:
            item.scope&&!space?<div className="dev-empty">终端记录已过期，请重新选择工作区。</div>:
            item.kind==='processes'&&tools&&!project.sourceBound&&serviceStatus(project)?
              <section className="dev-pane fc-console" aria-label="后台进程">
                <header className="dev-toolbar"><Activity size={17}/><h2>后台进程</h2></header>
                <div className="fc-jobs" data-scroll><Services project={project.id} status={serviceStatus(project)}
                  browse={browse} openRun={openRun} changed={refresh}/></div></section>:
            (['terminal','processes','editor'].includes(item.kind)||item.kind==='git'&&tools)&&(!project.sourceBound||!tools)?
              <div className="fc-empty" role="status">{!tools?'请在本机 ForChat 桌面端打开开发工作区。':
                <button className="mod-button primary" onClick={()=>folder(project)}>关联工作目录</button>}</div>:
            item.kind==='file'&&item.file?<HostFileView key={item.file.url.includes('/repository-file?')?updated+item.id:item.id} source={item.file} project={project} space={space} active={visible}
              edit={tools?editFile:undefined}
              expanded={expanded} expand={maximize} close={()=>close(item.id)}
              quote={(text,element)=>feedback(item.file!.runId??item.file!.url.match(/^\/runs\/([^/]+)\//)?.[1]??'',text,element)}/>:
            item.run&&!run?<div className="fc-empty" role="status">等待工作区同步这次运行。</div>:
            item.kind==='graph'&&run?<LiveGraph initialDiagnostics={route.diagnostics&&route.run===item.run} project={project} run={run} active={visible} refresh={refresh}
              openTerminal={id=>workflowTools('terminal',id)}
              focusWorker={(worker,delivery)=>{
                const next=spaces.filter(w=>w.run===run.id&&w.worker===worker&&(!delivery||w.delivery===delivery)).at(-1)
                if(next){waitForTree(undefined);focus(next.id)}
                else if(project.capabilities?.workerSpaces){
                  focus('');waitForTree({run:run.id,worker,delivery})
                  if(project.activeRunId===run.id)notify('此 Worker 尚无可用工作区。')
                }
              }}
              extendWork={(parent,task)=>feedback(run.id,task,undefined,parent)}
              openRun={openRun} discuss={()=>discuss(run)}/>:
            item.kind==='delivery'||item.kind==='versions'?<LiveDelivery project={project} run={run} active={visible}
              openRun={openRun} openFile={openFile} feedback={feedback} refresh={refresh}/>:
            item.kind==='editor'&&item.path?<Suspense fallback={<p className="dev-muted">正在打开编辑器…</p>}>
              <CodeEditor project={project.id} space={space} path={item.path} line={item.line} active={visible}
                dirty={value=>changeEditor(item.id,value)} onSaved={changed}
                files={()=>openDirectory(item.path!.split('/').slice(0,-1))} git={()=>open(page('git'))}/>
            </Suspense>:
            item.kind==='files'||item.kind==='editor'?<Repository project={project} space={space} active={visible} openFile={openFile}
              edit={tools?editFile:undefined} editing={item.kind==='editor'} revision={updated} initialPath={directory?.scope===(item.scope??'')?directory.parts:undefined}/>:
            item.kind==='terminal'||item.kind==='processes'?<ConsolePanel project={project.id} space={space} choices={spaces} dirty={unsavedScopes.has(item.scope??'')}
              projectHome={()=>{focusTerminal(undefined);changeScope('','terminal')}} active={visible}
              jobs={item.kind==='processes'} initial={space?undefined:item.kind==='terminal'?terminal:job} browse={browse} openRun={openRun}
              showJobs={id=>workflowTools('processes',id)} showTerminal={id=>workflowTools('terminal',id)}/>:
            item.kind==='git'&&tools?<GitWorkspace project={project} space={space} active={visible} openRun={openRun} edit={editFile}
              dirty={unsavedScopes.has(item.scope??'')} onChanged={changed} openSession={(id,message)=>nav.visit({page:'session',project:project.id,session:id,message})}/>:
            item.kind==='remote'?<RemoteProject key={project.id} project={project} active={visible} versions={()=>open(page('versions'))}/>:
            item.kind==='browser'&&space?<WorkerBrowser project={project} space={space} active={visible} feedback={feedback}
              initial={item.address} edit={editFile} expanded={expanded} expand={maximize} close={()=>close(item.id)}
              processes={()=>openTool('processes')} files={()=>open(page('files'))}/>:
            item.kind==='browser'?<ProjectBrowser project={project} active={visible} feedback={feedback} initial={item.address}/>:
            item.kind==='requirements'||item.kind==='git'?<ProjectRecords project={project} kind={item.kind} active={visible} openRun={openRun}
              openSession={(id,message)=>nav.visit({page:'session',project:project.id,session:id,message})}/>:catalog}
          </LivePage>
        })}
        {expanded&&session&&<div className="agent-dock">
          <div className="agent-pill"><button className="agent-open" onClick={()=>talk(!floating)}>
            {floating?<X size={15}/>:<MessageCircle size={16}/>}{floating?'收起浮动对话':'与 Agent 对话'}</button></div>
        </div>}
      </div>}/>
    </ProjectLinkProvider>
    {discard&&<Dialog label="还有未保存的编辑" className="dev-dialog" dismiss={()=>askClose(undefined)}>
      <p>{items.filter(t=>dirty.includes(t.id)&&discard.includes(t.id)).map(t=>t.path).join('、')}</p>
      <footer><button className="mod-button primary" onClick={()=>askClose(undefined)}>继续编辑</button>
        <button className="mod-button" onClick={()=>{closeMany(discard,true);askClose(undefined)}}>放弃修改并关闭</button></footer>
    </Dialog>}
    {recipient&&<Dialog label="引用到会话" dismiss={()=>chooseRecipient(undefined)} className="fc-pick-dialog">
      <p>{recipient.element?.tag} · {recipient.text}</p>
      <div className="fc-pick-recipients" data-scroll>
        {sessions.map(s=><button key={s.id} className="mod-button" onClick={()=>sendTo(s.id)}>
          <MessageSquare size={16}/><span className="truncate">{s.title}</span></button>)}
      </div>
      <footer><button className="mod-button primary" onClick={()=>start(project,id=>sendTo(id,true))}>
        <MessageCirclePlus size={15}/>新建会话并引用</button></footer>
    </Dialog>}
  </div>
}
