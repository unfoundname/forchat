import {useEffect,useState} from 'react'
import {AppWindow,ArrowUpFromLine,Check,ChevronsUpDown,CircleAlert,Globe,History,Link2Off,
  Monitor,MonitorCheck,Package,Plug,Redo2,Settings2,Square,Undo2,Zap} from 'lucide-react'
import {Dialog,IconButton,Menu} from '../../shared/ui'
import {useVersions,type AcceptedVersion} from '../delivery/useVersions'
import type {HostProject} from '../types'
import {Receive,DesktopControl,ProcessSummary} from './Assistance'
import {TargetDialog} from './TargetDialog'
import {timestamp,useRemote,type Job,type RemoteState,type Submit} from './useRemote'
import './remote.css'

const actions={start:'启动',stop:'停止',restart:'重启',publish:'部署',rollback:'回滚',detach:'解除关联'}
const results:Record<string,string>={started:'已启动',stopped:'已停止',restarted:'已重启',published:'部署成功',
  rolled_back:'已回滚',failed:'未完成',running:'进行中'}
type Action=keyof typeof actions
type Bundle={name:string;index?:number}

function deploymentFiles(version:AcceptedVersion|undefined,path:string):Bundle[]{
  const registered=(version?.artifacts??[]).flatMap(item=>{
    const source=String(item.path??'')
    const index=String(item.url??'').match(/\/artifacts\/(\d+)$/)?.[1]
    return item.type==='archive'&&source.toLowerCase().endsWith('.zip')&&index!=null?
      [{name:source,index:Number(index)}]:[]
  })
  return path?[{name:path},...registered.filter(file=>file.name!=='workspace/'+path)]:registered
}

function Jobs({jobs}:{jobs:Job[]}){
  const [all,toggle]=useState(false)
  if(!jobs.length)return null
  return <section aria-label="操作记录">
    <h3><History size={17}/>操作记录</h3>
    {(all?jobs:jobs.slice(0,4)).map(job=>{
      const bad=!!job.error||job.status==='failed'
      const Icon=bad?CircleAlert:job.status==='running'?History:Check
      const checks=job.checks.filter(c=>c.ok).length
      return <div className="fr-job" key={job.id} data-tone={bad?'warn':job.status==='running'?'':'good'}>
        <Icon size={15}/>
        <div>
          <div className="fr-job-head"><strong>{actions[job.action as Action]||job.action} {job.version}</strong>
            <span>{results[job.status]||job.status}</span>
            {!!job.checks.length&&<small>检查 {checks}/{job.checks.length}</small>}
          </div>
          <small>{job.plan?.target?.split(':')[0]} · {timestamp(job.startedAt)}
            {!!job.finishedAt&&' · '+Math.max(0,job.finishedAt-job.startedAt).toFixed(1)+' 秒'}</small>
          {job.error&&<p className="fr-error">{job.error}</p>}
        </div>
      </div>
    })}
    {jobs.length>4&&<button className="mod-button" onClick={()=>toggle(!all)}>{all?'收起记录':'全部 '+jobs.length+' 条记录'}</button>}
  </section>
}

type Props={project:HostProject;active:boolean;versions:()=>void}
type ManagedProps={state:RemoteState;busy:string;submit:Submit;edit:()=>void;versions:()=>void;accepted:AcceptedVersion[]
  loading:boolean;versionError:string}
function Managed({state,busy,submit,edit,versions,accepted,loading,versionError}:ManagedProps) {
  const {target,connection:conn,current,previous,history,paired}=state
  const [version,choose]=useState('')
  const [selection,pick]=useState<{id:string;name:string}>()
  const [confirm,setConfirm]=useState<{action:Action;version?:AcceptedVersion;file?:Bundle}>()
  if(!target)return <>
    <div className="fr-welcome">
      <svg className="fr-diagram" viewBox="0 0 180 66" aria-hidden="true" fill="none" stroke="currentColor"
        strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8">
        <rect x="5" y="8" width="58" height="39" rx="6"/><path d="M23 56h22M34 47v9M15 38h18"/>
        <path d="M70 30h9m23 0h9" strokeDasharray="2 4"/>
        <circle cx="90" cy="30" r="6.5" className="fr-link"/>
        <rect x="116" y="8" width="58" height="39" rx="6"/><path d="M134 56h22M145 47v9"/>
        <path d="M139 26l5 5 9-10" className="fr-link" strokeWidth="2.5"/>
      </svg>
      <h2>连接另一台电脑</h2>
      <p>从这里部署已验收版本、管理应用，或向对方请求桌面协助。</p>
      <button className="mod-button primary" onClick={edit}><Plug size={16}/>添加远程目标</button>
      <small>在同一局域网内，请对方先打开「本机接收」。</small>
    </div>
    <Jobs jobs={history}/>
  </>
  const app=target.kind==='application'
  const waiting=history[0]?.status==='running'
  const locked=!!busy||waiting
  const versionChoice=accepted.find(v=>v.runId===version)??accepted[0]
  const files=app?deploymentFiles(versionChoice,target.archivePath):[]
  const bundle=files.find(f=>selection?.id===versionChoice.runId&&f.name===selection.name)??files[0]
  const active=conn?.process?.status==='running'
  const ready=!!conn?.ok
  const capable=ready&&(!app||!!conn?.entry)
  const info=conn?.hostname||target.host
  const mode=target.transport==='lan'?'局域网直连':app?'SSH':'静态站点'
  const Device=app?ready?MonitorCheck:Monitor:Globe
  const siteCheck=app?undefined:conn?.checks?.filter(c=>c.phase!=='package').at(-1)
  const stateName=busy==='probe'?'正在连接':app&&!paired?'待配对':ready?'已连接':conn?'连接失败':'待连接'
  const checks=history[0]
  async function act(action:Action){
    const body=action==='publish'?{versionId:confirm?.version?.runId,artifactIndex:confirm?.file?.index}:
      action==='detach'?{host:target?.host}:{}
    setConfirm(undefined)
    await submit(action,body)
  }
  return <>
    <div className="fr-title">
      <Device size={22}/><h2 title={info}>{info}</h2>
      <span className="fr-status" data-tone={ready?'good':conn?.error?'warn':''}>{stateName}</span>
      <div className="fr-spacer"/>
      <IconButton icon={Settings2} label="连接设置" disabled={locked} onClick={edit}/>
    </div>
    <div className="fr-meta"><span>{mode} · {target.transport!=='lan'&&target.username+'@'}{target.host}:{target.port}</span>
      {ready&&conn.system&&<span>{conn.system}</span>}{conn&&<span>核对于 {timestamp(conn.checkedAt)}</span>}</div>
    {conn?.error&&<p className="fr-error" role="status">{conn.error}</p>}
    {!ready&&<div className="fr-actions">
      {app&&(!paired||target.transport==='lan'&&conn?.error)&&
        <button className="mod-button primary" disabled={locked} onClick={edit}>重新配对</button>}
      {(!app||paired)&&<button className={'mod-button'+(target.transport==='lan'&&conn?.error?'':' primary')}
        disabled={locked} onClick={()=>submit('probe')}><Plug size={15}/>{conn?.error?'重连原地址':'连接'}</button>}
    </div>}
    {waiting&&<p role="status">正在{actions[checks.action as Action]}，等待接收端回执…</p>}
    {app&&(conn?.desktopAvailable||state.desktop||ready&&!conn?.entry)&&
      <DesktopControl canAsk={!!conn?.desktopAvailable} desktop={state.desktop} busy={busy} submit={submit}/>}
    {(capable||current||!app)&&<section>
      <h3><AppWindow size={17}/>{app?'应用运行':'线上站点'}{current&&<span className="fr-version">{current.version}</span>}</h3>
      {!ready?<p>等待核对当前状态。</p>:app?<>
        <p>{conn.entry||'本次仅允许桌面协助'}</p>
        {conn.process&&<ProcessSummary info={conn.process}/>}
        {current&&capable&&<div className="fr-actions">
          {active?<button className="mod-button" disabled={locked} onClick={()=>setConfirm({action:'stop'})}><Square size={14}/>停止</button>:
            <button className="mod-button" disabled={locked} onClick={()=>act('start')}><Zap size={15}/>启动</button>}
          <button className="mod-button" disabled={locked} onClick={()=>setConfirm({action:'restart'})}><Redo2 size={16}/>重启</button>
        </div>}
      </>:<><p>{target.healthUrl}</p><p>{target.remoteDirectory}</p>
        {siteCheck&&<p className={siteCheck.ok?'':'fr-error'}>
          {siteCheck.ok?'首页校验通过':'首页校验未通过'}{siteCheck.status?' · HTTP '+siteCheck.status:''}
        </p>}
      </>}
    </section>}
    {(capable||!app)&&<section>
      <h3><Package size={17}/>版本部署</h3>
      {loading&&!accepted.length?<p>正在读取验收版本…</p>:versionError?<p role="alert">{versionError}</p>:
        !versionChoice?<p>还没有通过验收的版本。<button className="fr-inline" onClick={versions}>查看项目版本</button></p>:<>
          <div className="fr-actions">
            <Menu label="选择验收版本" align="left" className="mod-button fr-select" filterLabel="查找验收版本"
              choices={accepted.map(v=>({key:v.runId,label:v.title+' · '+(v.acceptedAt?timestamp(v.acceptedAt):v.runId),
                action:()=>choose(v.runId),selected:v.runId===versionChoice.runId}))}>
              {versionChoice.title}<ChevronsUpDown size={14}/>
            </Menu>
            {files.length>1&&<Menu label="选择交付包" align="left" className="mod-button fr-select fr-archive"
              choices={files.map(f=>({label:f.name,key:f.name,selected:f===bundle,action:()=>pick({name:f.name,id:versionChoice.runId})}))}>
              <span className="truncate">{bundle.name.split('/').pop()}</span><ChevronsUpDown size={14}/>
            </Menu>}
            <button className="mod-button primary" disabled={!capable||locked||app&&!bundle}
              onClick={()=>setConfirm({action:'publish',version:versionChoice,file:bundle})}><ArrowUpFromLine size={15}/>{app?'部署并启动':'部署站点'}</button>
          </div>
          {app&&!bundle?<p>未登记 ZIP 交付包。<button className="fr-inline" onClick={edit} disabled={locked}>指定版本内的路径</button></p>:
            <p>{app?bundle?.name:target.siteDirectory} · 快照 {versionChoice.snapshotSha256.slice(0,10)}</p>}
        </>}
      {previous&&<div className="fr-actions">
        <button className="mod-button" disabled={!capable||locked} onClick={()=>setConfirm({action:'rollback'})}>
          <Undo2 size={15}/>回滚到 {previous.version}</button>
      </div>}
    </section>}
    <Jobs jobs={history}/>
    <div className="fr-actions fr-bottom">
      <button className="mod-button" disabled={locked} onClick={()=>setConfirm({action:'detach'})}><Link2Off size={15}/>解除关联</button>
    </div>
    {confirm&&<Dialog label={actions[confirm.action]+(confirm.version?' '+confirm.version.title:'')} className="fr-dialog"
      dismiss={()=>{if(!busy)setConfirm(undefined)}}>
      <p>{confirm.action==='detach'?'清除本机连接并结束桌面协助，远端应用将继续运行。':
        confirm.action==='publish'?'向 '+info+' 发布 '+confirm.version?.title+'。'+(app?'对方将以本机账号运行 '+conn?.entry+'。':'将检查站点首页。'):
        confirm.action==='rollback'?'将 '+info+' 恢复到 '+previous?.version+'。':
        '将'+actions[confirm.action]+' '+info+' 上的 '+current?.version+' 应用。'}</p>
      {confirm.file&&<p>{confirm.file.name}</p>}
      <div className="fr-actions fr-footer">
        <button className="mod-button" disabled={!!busy} onClick={()=>setConfirm(undefined)}>取消</button>
        <button className="mod-button primary" disabled={locked} onClick={()=>act(confirm.action)}>确认{actions[confirm.action]}</button>
      </div>
    </Dialog>}
  </>
}

export function RemoteProject({project,active,versions}:Props) {
  const {path,state,busy,submit,error,offline}=useRemote(project.id,active)
  const [side,select]=useState<boolean>()
  const [editing,edit]=useState(false)
  const [ticket,remember]=useState<{code:string;receiver:NonNullable<RemoteState['receiver']>}>()
  const enabled=!!state?.receiver
  const receive=side??(enabled&&!state?.target)
  const pending=state?.receiver?.desktop?.status==='pending'
  useEffect(()=>{if(pending&&!editing)select(true)},[pending,editing])
  const source=useVersions(project.id,active&&!receive&&!!state?.target,project.acceptedRunId)
  const current=state?.receiver
  const code=ticket&&current&&ticket.receiver.since===current.since&&ticket.receiver.expiresAt===current.expiresAt?ticket.code:''
  useEffect(()=>{if(!enabled||current?.projectId||current?.pairing==='expired')remember(undefined)},[enabled,current?.projectId,current?.pairing])
  return <div className="fr-page" data-scroll>
    <div className="fr-tabs">
      <div className="switcher">
        <button aria-pressed={!receive} onClick={()=>select(false)}>管理远端</button>
        <button aria-pressed={receive} onClick={()=>select(true)}>本机接收{enabled&&<i data-pending={pending}/>}</button>
      </div>
      {pending&&!receive&&<button className="mod-button" onClick={()=>select(true)}>查看桌面请求</button>}
    </div>
    <div className="fr-body" key={String(receive)}>
      {error&&!editing&&<p role="alert">{error}</p>}
      {!state?!error&&<p role="status">正在读取项目配置…</p>:offline?<p>本机服务不可用，远程状态待核对。</p>:
        receive?<Receive path={path} receiver={state.receiver} submit={submit} busy={busy} code={code} remember={remember}/>:
        <Managed state={state} submit={submit} busy={busy} edit={()=>edit(true)} versions={versions}
          accepted={source.accepted} loading={source.loading} versionError={source.error}/>}
    </div>
    {state&&editing&&<TargetDialog path={path} state={state} busy={busy} error={error} submit={submit} close={()=>edit(false)}/>}
  </div>
}
