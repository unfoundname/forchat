import { useMemo, type ReactNode } from 'react'
import {
  Activity, ArrowUpRight, ChevronDown, CircleAlert, CircleCheck, CircleStop, Columns2, Copy, FileDiff,
  GitBranch, GitCommitHorizontal, History, ListChecks, MessageSquare, Network, PanelRightOpen, ScanSearch,
} from 'lucide-react'
import type { Repository } from '../data/repositories'
import { instanceState, type Run } from '../data/runs'
import { sampleOf } from '../data/sessionSamples'
import { incidents } from '../dispatch/incidents'
import { needsAction } from '../dispatch/IncidentList'
import type { Monitor } from '../dispatch/model'
import { fileName, fileStatus } from '../project/changes'
import { suggestPair } from '../project/DeliveryReview'
import { isLocalRepository } from '../project/local'
import { hasResult, isProcessing, projectVersions, runStage } from '../project/versionModel'
import { RequirementTree } from '../requirements/Tree'
import type { Forest } from '../requirements/model'
import type { ConversationStore } from '../session/model'
import { Glyph, type GlyphName } from '../shared/Glyph'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { usePreference } from '../shared/preferences'
import { Menu } from '../shared/ui'
import type { PanelId } from './layoutModel'
import './deskPanels.css'

type Props = {
  id:PanelId;monitor:Monitor;store:ConversationStore;track:Monitor['select'];repo:Repository;forest:Forest
}

const topics:Record<string,GlyphName>={
  voice:'headset',room:'orchestrator',search:'search',transfer:'archive',notify:'audio',
  profile:'review',unread:'browser',harbor:'book',lighthouse:'write',sources:'document',portfolio:'image',
}

function Empty({children,label,go}:{children:ReactNode;label:string;go:()=>void}) {
  return <div className="dp-empty"><p>{children}</p><button onClick={go}>{label}<ArrowUpRight size={14}/></button></div>
}

function start({monitor,store,repo}:Props) {
  const owner=store.list.find(s=>s.projectId===repo.id)
  monitor.openSession(owner?.id??store.create(repo.project))
}

function Needs(props:Props) {
  const {monitor,repo,forest}=props
  return <div className="dp-needs">
    {forest.byId.size?<RequirementTree forest={forest} scopeKey={'desk.'+repo.id}
      select={need=>monitor.browse({id:repo.id,section:'requirements',need})}/>:
      <Empty label="打开会话" go={()=>start(props)}>在会话中提出需求后，可以在这里跟踪进展。</Empty>}
  </div>
}

function Git({monitor,repo,forest,store,track}:Props) {
  const [saved,save]=usePreference('desk.git.'+repo.id,{branch:'',commits:false})
  const branch=repo.branches.find(b=>b.name===saved.branch)??repo.branches[0]
  if(isLocalRepository(repo)||!branch)return <div className="dp-git">
    <Empty label="查看项目文件" go={()=>monitor.browse({id:repo.id,section:'files'})}>
      目录仅供只读预览，尚未连接本机 Git。
    </Empty>
  </div>
  const show=(mode:boolean)=>save({branch:branch.name,commits:mode})
  const open=(file?:string,commit?:string)=>monitor.browse({
    id:repo.id,section:'git',branch:branch.name,file,commit,pane:commit?'commits':'changes',
  })
  return <div className="dp-git dp-body">
    <div className="dp-tools">
      <Menu label="工作台切换分支" className="dp-branch" align="left" choices={repo.branches.map(b=>({
        label:b.name,selected:b===branch,action:()=>save({...saved,branch:b.name}),
      }))}><GitBranch size={14}/><span className="truncate">{branch.name}</span><ChevronDown size={13}/></Menu>
      <div className="spacer"/>
      <button aria-pressed={!saved.commits} onClick={()=>show(false)}>变更 {branch.changes.length}</button>
      <button aria-pressed={saved.commits} onClick={()=>show(true)}>提交 {branch.commits.length}</button>
    </div>
    <div className="dp-scroll">
      {saved.commits?branch.commits.map(c=>
        <button className="dp-row dp-compact" key={c.hash} onClick={()=>open(undefined,c.hash)} title={c.title}
          onContextMenu={e=>menuFor(e,[
            {label:'查看提交文件',icon:GitCommitHorizontal,action:()=>open(undefined,c.hash)},
            {label:'复制提交哈希',icon:Copy,action:()=>copyText(c.hash)},
            {label:'复制提交说明',icon:Copy,action:()=>copyText(c.title)},
          ])}>
          <GitCommitHorizontal size={16}/><span className="truncate">{c.title}</span><small>{c.hash}</small>
        </button>):branch.changes.map(patch=>{
          const node=forest.forWorker(patch.runId,patch.workerId)
          const run=store.records.find(r=>r.id===patch.runId&&r.workers.some(w=>w.id===patch.workerId))
          const choices:ContextAction[]=[{label:'查看文件差异',icon:FileDiff,action:()=>open(patch.path)}]
          if(node)choices.push({label:'定位需求',icon:ListChecks,
            action:()=>monitor.browse({id:repo.id,section:'requirements',need:node.id})})
          if(node&&run)choices.push({label:'定位来源 Worker',icon:Network,action:()=>track(run,patch.workerId)})
          choices.push({label:'复制相对路径',icon:Copy,action:()=>copyText(patch.path),separator:true})
          return <button key={patch.path} title={patch.path} className="dp-row dp-compact"
            onClick={()=>open(patch.path)} onContextMenu={e=>menuFor(e,choices)}>
            <FileDiff size={15}/><span className="dp-path"><span className="truncate">{fileName(patch.path)}</span>
              <small className="truncate">{patch.path.slice(0,-fileName(patch.path).length)}</small></span>
            <small>{fileStatus(patch)}</small>
          </button>
        })}
      {!(saved.commits?branch.commits:branch.changes).length&&
        <Empty label={saved.commits?'查看变更':'查看提交记录'} go={()=>show(!saved.commits)}>
          {saved.commits?'此分支暂无提交':'此分支没有未提交的变更'}
        </Empty>}
    </div>
  </div>
}

function Records(props:Props) {
  const {id,monitor,repo,store,track}=props
  const history=useMemo(()=>projectVersions(store.records,store.list,repo),[store.records,store.list,repo])
  const [filter,select]=usePreference('desk.'+id+'.'+repo.id,false)
  const open=(run:Run)=>monitor.discuss(run)
  if(id==='incidents'){
    const items=incidents(history.rows.map(v=>v.run))
    const live=items.filter(needsAction)
    const rows=filter?items:live
    return <div className="dp-body dp-incidents">
      <div className="dp-tools">
        <button aria-pressed={!filter} onClick={()=>select(false)}>待处理 {live.length}</button>
        <button aria-pressed={filter} onClick={()=>select(true)}>全部记录 {items.length}</button>
      </div>
      <div className="dp-scroll">{rows.map(i=>{
        const status=i.state==='resolved'?'已恢复':i.state==='stopped'?'已停止':i.state==='recovering'?'恢复中':i.successor?'重试未通过':'待处理'
        const mark={open:CircleAlert,recovering:History,resolved:CircleCheck,stopped:CircleStop}
        const Icon=mark[i.state]
        const locate=()=>monitor.diagnose(i.run,i.worker?.id??i.run.workers[0]?.id)
        return <button key={i.id} className="dp-row" title={i.path.join(' / ')+'\n'+i.detail}
          onClick={locate} onContextMenu={e=>menuFor(e,[
            {label:'定位异常实例',icon:ScanSearch,action:locate},
            {label:'打开来源会话',icon:MessageSquare,action:()=>open(i.run)},
            {label:'复制排查信息',icon:Copy,action:()=>copyText(i.run.title+'\n'+i.detail)},
          ])}>
          <Icon size={17}/><span className="dp-info">
            <b className="truncate">{i.title}</b><small className="truncate">{i.detail}</small>
          </span><small>{status}</small>
        </button>
      })}</div>
      {!rows.length&&<Empty label={items.length?'查看恢复记录':'查看项目会话'}
        go={()=>items.length?select(true):monitor.browse({id:repo.id,section:'sessions'})}>
        {items.length?'当前没有待处理异常':'这个项目暂无异常记录'}
      </Empty>}
    </div>
  }
  const delivery=id==='deliveries'
  const items=delivery?history.rows.filter(v=>hasResult(v.run)):history.rows
  const pending=items.filter(v=>delivery?v.run.status==='review':isProcessing(v.run))
  const rows=filter?pending:items
  const compare=(compare:string)=>monitor.browse({id:repo.id,section:'artifacts',compare})
  return <div className={'dp-body dp-'+id}>
    <div className="dp-tools">
      <button aria-pressed={!filter} onClick={()=>select(false)}>全部 {items.length}</button>
      <button aria-pressed={filter} onClick={()=>select(true)}>{delivery?'待验收':'进行中'} {pending.length}</button>
      {delivery&&items.length>1&&<><span className="spacer"/>
        <button onClick={()=>compare(suggestPair(history))}><Columns2 size={14}/>并排验收</button></>}
    </div>
    <div className="dp-scroll">{rows.map(({run,version,session})=>{
      const root=run.workers[0]
      const sample=sampleOf(run)
      const title=delivery?sample.artifactTitle:run.title
      const live=run.workers.filter(w=>instanceState(run,w)==='running').length
      const detail=delivery?session.title:run.error||root.action
      const show=()=>delivery?open(run):track(run)
      const choices:ContextAction[]=[{label:'查看运行拓扑',icon:Network,action:()=>track(run)},
        {label:'打开来源会话',icon:MessageSquare,action:()=>monitor.openSession(session.id,run)}]
      if(hasResult(run))choices.unshift({label:'查看交付物',icon:PanelRightOpen,action:()=>open(run)})
      if(delivery&&items.length>1)choices.push({label:'并排验收',icon:Columns2,action:()=>compare(suggestPair(history,run.id))})
      choices.push({label:'复制运行编号',icon:Copy,action:()=>copyText(run.id),separator:true})
      return <button key={run.id} className="dp-row" title={title+'\n'+detail} data-run={run.id}
        onClick={show} onContextMenu={e=>menuFor(e,choices)}>
        <Glyph glyph={delivery?(sample.paragraphs.length?'document':'browser'):topics[run.id]??root.glyph}/>
        <span className="dp-info"><b className="truncate">{title}</b><small className="truncate">
          {delivery?'V'+version:run.workflow} · {detail}
        </small></span>
        {!delivery&&live>0&&<small className="dp-live" title="运行中的 Worker 数"><Activity size={13}/>{live}</small>}
        <small className="dp-state">{runStage(run,store.accepted)}</small>
      </button>
    })}</div>
    {!rows.length&&<Empty label={items.length?'查看全部':'进入会话'} go={()=>items.length?select(false):start(props)}>
      {delivery?(filter?'暂无待验收的交付':'运行完成后可在这里查看交付物'):(filter?'当前没有进行中的运行':'在会话中提交需求后，运行会显示在这里')}
    </Empty>}
  </div>
}

export function DeskPanelBody(props:Props) {
  switch(props.id) {
    case 'needs':return <Needs {...props}/>
    case 'git':return <Git {...props}/>
    case 'incidents':case 'deliveries':case 'runs':return <Records key={props.id} {...props}/>
    default:return null
  }
}
