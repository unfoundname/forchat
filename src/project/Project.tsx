import { lazy, useState, useSyncExternalStore } from 'react'
import type { Memory } from '../knowledge/model'
import {
  Activity as Pulse, CircleCheck, FolderClosed, GitBranch, Inbox, MessageSquare, Search, SquarePen,
  Copy, Files, Link, Network, PanelRightOpen,
} from 'lucide-react'
import type { Repository } from '../data/repositories'
import { sampleOf } from '../data/sessionSamples'
import { type Monitor } from '../dispatch/model'
import { type ConversationStore } from '../session/model'
import { Versions } from './Versions'
import { DeliveryReview } from './DeliveryReview'
import { projectVersions, runStage, isProcessing } from './versionModel'
import './versions.css'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { projectHash } from './changes'
import { Workspace } from '../workspace/Workspace'
import { type FileRef, useForest } from '../requirements/model'
import { RequirementTree } from '../requirements/Tree'
import { RequirementDetail } from '../requirements/Detail'
import { CopyButton, Diff } from './Diff'
import { FolderArt } from './FolderArt'
import { useRepository } from './useRepository'
import './project.css'
import { GitPanel } from './GitPanel'
import { isLocalRepository, linkedFolder, subscribeFolders } from './local'
import { useProjectFiles } from './ProjectFiles'

interface Props { monitor:Monitor; store:ConversationStore; track:Monitor['select'];memory:Memory }
const Desk=lazy(async()=>({default:(await import('../workspace/Desk')).Desk}))

function ProjectHeader({ repo, start, files }:{repo:Repository; start:()=>void;files:()=>void}) {
  const linked = useSyncExternalStore(subscribeFolders,()=>linkedFolder(repo))
  const actions:ContextAction[]=[
    {label:'新建会话',icon:SquarePen,action:start},
    {label:'查看项目文件',icon:Files,action:files},
    {label:'复制项目名称',icon:Copy,action:()=>copyText(repo.project),separator:true},
    {label:isLocalRepository(repo)?'复制目录名称':'复制项目路径',icon:FolderClosed,action:()=>copyText(repo.path)},
  ]
  return <header className="repo-header" onContextMenu={event=>menuFor(event,actions)}>
    <FolderArt id={repo.id}/>
    <div className="repo-title">
      <div className="repo-name">
        <h1 title={repo.project}>{repo.project}</h1>
        {isLocalRepository(repo) ? <div className="connection-state">
          <button title="管理目录关联" onClick={files}><FolderClosed size={14}/>{linked ? linked.handle ? '浏览器已关联' : '浏览器快照' : '需重新选择'}</button>
          <span>桌面服务未绑定</span>
        </div> :
        <span className="repo-path"><FolderClosed size={14}/><span className="truncate" title={repo.path}>示例 · {repo.path}</span>
          <CopyButton label="复制项目路径" value={repo.path}/>
        </span>}
      </div>
      <p>{isLocalRepository(repo) ? linked ? '目录仅供本机只读预览，未连接工作树或 Git。' : '会话记录已保留。重新选择目录后即可查看本地文件。' : repo.summary}</p>
    </div>
    <div className="spacer"/>
    <button className="start-session" onClick={start} aria-label="新建项目会话" title="新建会话">
      <SquarePen size={16}/><span>新建会话</span>
    </button>
  </header>
}

function Activity({monitor,store,history,forest,track}:Props & {history:ReturnType<typeof projectVersions>;forest:ReturnType<typeof useForest>}) {
  const [query,setQuery] = useState('')
  const counts=new Map<string,number>()
  for(const node of forest.byId.values())counts.set(node.owner.id,(counts.get(node.owner.id)??0)+1)
  const sessions = store.list.filter(s=>s.projectId===monitor.repo!.id)
  const results = sessions.filter(s=>[s.title,...s.runIds.map(id=>{
    const run = history.versions.get(id)?.run
    return run && sampleOf(run)?.request
  }),...(store.inbox[s.id]??[]).map(t=>t.body)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  return <section className="work-results">
    <label className="need-search"><Search size={16}/>
      <input type="text" aria-label="搜索会话" value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索会话或需求原文"/>
    </label>
    <div className="project-conversations">
      {results.map(s=>{
        const runs=s.runIds.flatMap(id=>history.versions.get(id)?.run ?? [])
        const last=runs.filter(r=>r.submittedAt!=null&&isProcessing(r)&&r.status!=='queued').at(-1) ?? runs.at(-1)
        const turns=store.inbox[s.id] ?? []
        const prompt=turns.at(-1)?.body ?? (last ? sampleOf(last)?.request : '尚无消息')
        const count=counts.get(s.id)??0
        const State = last?.status==='review' ? Inbox : last?.status==='done' ? CircleCheck : Pulse
        const actions:ContextAction[]=[
          {label:'打开会话',icon:MessageSquare,action:()=>monitor.openSession(s.id)},
        ]
        if (last) {
          actions.push({label:'查看最近运行',icon:Network,action:()=>track(last)})
          const delivery = runs.filter(r=>['feedback','review','done'].includes(r.status)).at(-1)
          if (delivery) actions.push({label:'查看最近交付',icon:PanelRightOpen,action:()=>monitor.discuss(delivery)})
        }
        actions.push(
          {label:'复制会话名称',icon:Copy,action:()=>copyText(s.title),separator:true},
          {label:'复制会话链接',icon:Link,action:()=>copyText(new URL('#session/'+s.id,location.href).href)},
        )
        return <button key={s.id} onContextMenu={event=>menuFor(event,actions)} onClick={()=>monitor.openSession(s.id)}>
          <MessageSquare size={17}/>
          <span className="output-name">
            <b className="truncate">{s.title}</b><small className="truncate">{prompt}</small>
          </span>
          <span className="spacer"/>
          <span className="session-counts">{runs.length} 次运行</span>
          <span className="session-counts">{count} 项需求</span>
          <span className="last-status">{!last ? (turns.some(t=>t.proposal?.status==='proposed')?'待确认':'新会话') : <><State size={14}/>{runStage(last,store.accepted)}</>}</span>
        </button>
      })}
    </div>
    {!results.length && <div className="need-empty">没有匹配的内容</div>}
  </section>
}

export function Project(props:Props) {
  const {monitor,store,track} = props
  const view = monitor.workspace!
  const git = useRepository(monitor.repo!,view)
  const {repo,branch,file,commit} = git
  const forest = useForest(store,repo)
  const files = !commit && file && git.changes.includes(file) ? git.changes : git.files
  const review = file && {patch:file, branch:branch.name, commit:commit?.hash}
  const history = projectVersions(store.records,store.list,repo)
  const run = file && history.versions.get(file.runId)?.run
  // The first task can be started from a file's floating composer. Its
  // arrival must not unmount the file being reviewed.
  const [initialSection]=useState(()=>isLocalRepository(repo)&&!forest.byId.size?'files':'requirements')
  const active=view.section??initialSection
  const explorer = useProjectFiles({store,repo,openSession:monitor.openSession,track,branch:branch.name,active:active==='files'})
  if(active==='artifacts'&&view.compare)return <DeliveryReview history={history} monitor={monitor} track={track}/>
  if(active==='desk')return <Desk {...props} repo={repo} forest={forest}/>
  const node = view.need && forest.byId.get(view.need)
  const tabs = [
    {id:'requirements',name:'需求',count:forest.byId.size},
    {id:'sessions',name:'会话',count:forest.sessions.length},
    {id:'artifacts',name:'交付物',count:history.rows.length},
    {id:'files',name:'文件',count:undefined},
    {id:'git',name:'Git',count:repo.branches.length ? repo.branches.reduce((n,b)=>n+b.changes.length,0) : undefined},
    {id:'desk',name:'工作台',count:undefined},
  ] as const
  const select = (need?:string) => monitor.browse({id:repo.id,section:'requirements',need,branch:view.branch})
  function openFile(ref:FileRef) {
    monitor.browse({id:repo.id,section:'git',branch:ref.branch,commit:ref.commit,file:ref.patch.path})
  }
  function close() {
    monitor.browse({...view,pane:commit ? 'commits' : 'changes',file:undefined,commit:undefined})
  }
  const header = <>
    <ProjectHeader repo={repo} files={()=>monitor.browse({id:repo.id,section:'files'})} start={()=>monitor.openSession(store.create(repo.project))}/>
    <div className="work-tabs project-tabs" role="group" aria-label="项目内容">
      {tabs.map(t => <button key={t.id} aria-pressed={active===t.id}
        onContextMenu={e=>menuFor(e,[
          {label:'复制页面链接',icon:Link,action:()=>copyText(new URL(projectHash({
            id:repo.id,section:t.id,branch:view.branch,
          }),location.href).href)},
          {label:'新建项目会话',icon:SquarePen,action:()=>monitor.openSession(store.create(repo.project))},
        ])}
        title={t.id==='git' && repo.branches.length ? '所有分支未提交的文件数' : t.id==='artifacts' ? '运行和交付版本' : t.name}
        onClick={()=>monitor.browse({id:repo.id,section:t.id,branch:view.branch})}>
        {t.id==='git' && <GitBranch size={15}/>}{t.name}
        {t.count !== undefined && <small>{t.count}{t.id==='git' && <span className="git-count-label"> 个未提交文件</span>}</small>}
      </button>)}
    </div>
  </>
  return <Workspace split="changes" header={header}
    panels={[{id:active,content:active==='requirements' ?
      <RequirementTree forest={forest} scopeKey={'project.'+repo.id} selected={view.need} select={select}/> :
      active==='files' ? explorer.panel :
      active==='artifacts' ? <Versions history={history} accepted={store.accepted} monitor={monitor} track={track}/> :
      active==='git' && (isLocalRepository(repo) || !repo.branches.length) ? <div className="folder-message">
        <GitBranch size={29}/><p>尚未连接本机 Git。项目文件可以只读预览。</p>
        <button className="project-picker" onClick={()=>monitor.browse({id:repo.id,section:'files'})}>查看文件</button>
      </div> :
      active==='git' ? <GitPanel monitor={monitor} store={store} git={git} onRequirement={(runId,workerId)=>select(forest.forWorker(runId,workerId)?.id)}/> :
      <Activity {...props} history={history} forest={forest}/>}]}
    companion={active==='files' ? explorer.preview :
      active==='requirements' && node ?
      <RequirementDetail key={node.id} node={node} close={()=>select()} jump={select} track={track}
        openFile={openFile} discuss={()=>monitor.openSession(node.owner.id,node.run,node.stage==='proposed'?node.turn?.id:undefined)}
        addChild={()=>monitor.appendChild(node.owner.id,node.id,node.run)}/> :
      active==='git' && review && run && <Diff key={branch.name + commit?.hash + review.patch.path}
        review={review} run={run} close={close} locate={track} discuss={()=>monitor.discuss(run,review)}
        siblings={{index:files.indexOf(review.patch),total:files.length,
          switchFile:index => monitor.browse({...view,file:files[index].path})}}/>}/>
}

