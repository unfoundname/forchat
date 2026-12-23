import {useEffect,useRef,useState} from 'react'
import {ArrowDownToLine,ArrowUpFromLine,Check,ChevronsUpDown,CloudDownload,
  FilePenLine,GitBranch,GitCommitHorizontal,GitMerge,Minus,Plus,Undo2} from 'lucide-react'
import {Dialog,IconButton,Menu} from '../../shared/ui'
import {errorText,get,post} from '../api'
import {useAutoRefresh} from '../useAutoRefresh'
import type {RecordProps} from '../records/ProjectRecords'
import {GitHistory,PatchText} from '../records/GitHistory'
import {authority,workspaceURL,type WorkerSpace} from './workspace'
import './development.css'

type Change={path:string;index:string;worktree:string;conflict:boolean}
type Branch={name:string;head:string}
type Status={available:boolean;version:string;head?:string;branch?:string;upstream?:string;ahead?:number;behind?:number
  changes:Change[];branches:Branch[];remotes:string[];operation?:'revert'|'merge'|'other';hidden?:number;blockedIndex?:boolean}
type Area='index'|'worktree'
type Props=RecordProps&{edit:(path:string)=>void;dirty:boolean;onChanged:()=>void;space?:WorkerSpace}
type Choice={action:'switch'|'merge'|'branch'|'revert'|'abort'|'continue'|'push'|'pull'|'init';target?:string;version:string}
const labels={init:'初始化仓库',switch:'切换分支',merge:'合并分支',branch:'新建分支',revert:'撤销最近提交',
  abort:'中止操作',continue:'继续操作',push:'推送到远端',pull:'拉取远端分支'}
const fileState:Record<string,string>={'?':'新增',A:'增加',M:'修改',D:'删除',U:'冲突',T:'类型变化'}

function Changes({api,active,version,area,files,edit,disabled,apply,title}:{
  api:string;active:boolean;version:string;area:Area;files:Change[];edit:Props['edit'];disabled:boolean;title:string
  apply:(paths:string[])=>void
}) {
  const [open,select]=useState('')
  const [patch,show]=useState<{path:string;text?:string;error?:string}>()
  const staged=area==='index'
  const action=staged?'取消暂存':'暂存'
  const Icon=staged?Minus:Plus
  const names=files.map(f=>f.path)
  const selected=names.includes(open)?open:''
  useEffect(()=>{
    if(!active||!selected)return
    const ctl=new AbortController()
    const params=new URLSearchParams({area,path:selected})
    void get<{path:string;area:string;patch:string;version:string}>(api+'?'+params,ctl.signal).then(value=>{
      if(ctl.signal.aborted||value.path!==selected||value.area!==area)return
      if(value.version!==version)throw Error('文件正在变化，正在核对新的差异。')
      show({path:selected,text:value.patch})
    }).catch(e=>{if(!ctl.signal.aborted)show({path:selected,error:errorText(e)})})
    return ()=>ctl.abort()
  },[api,active,selected,version,area])
  if(!files.length)return null
  return <section className="dev-changes" aria-label={title}>
    <div className="dev-line"><h3>{title}</h3><small>{files.length}</small><span className="spacer"/>
      {files.length>1&&<button className="mod-button" disabled={disabled} onClick={()=>apply(names)}>
        <Icon size={14}/>{staged?'全部取消暂存':'暂存全部'}</button>}</div>
    {files.map(f=>{
      const state=f.conflict?'冲突':fileState[f[area]]??f[area]
      const on=open===f.path
      return <article key={f.path}>
        <div className="dev-line dev-file-change">
          <button className="dev-change-name" aria-expanded={on} onClick={()=>{show(undefined);select(on?'':f.path)}}
            title={f.path} aria-label={'查看'+title+'差异 '+f.path}>
            <small data-kind={f.conflict?'U':f[area]}>{state}</small><span className="truncate">{f.path}</span>
          </button>
          {f.worktree!=='D'&&!(f.index==='D'&&!f.worktree)&&<IconButton label={'编辑 '+f.path}
            icon={FilePenLine} size={15} onClick={()=>edit(f.path)}/>}
          <IconButton label={action+' '+f.path} icon={Icon} size={16} disabled={disabled} onClick={()=>apply([f.path])}/>
        </div>
        {on&&(patch?.path===f.path&&patch.text?<PatchText text={patch.text} file={f.path}/>:
          <p className="dev-muted">{patch?.path===f.path?patch.error??'没有文本差异':'正在读取差异…'}</p>)}
      </article>
    })}
  </section>
}

export function GitWorkspace({edit,dirty,onChanged,...props}:Props){
  const {project,active}=props
  const {space}=props
  const api=workspaceURL(project.id,space)+'git'
  const [history,tab]=useState(false)
  const [state,set]=useState<Status>()
  const [busy,working]=useState('')
  const [warning,warn]=useState('')
  const [error,fail]=useState('')
  const [choice,choose]=useState<Choice>()
  const [message,describe]=useState('')
  const [branch,type]=useState('')
  const [origin,select]=useState('')
  const [receipt,note]=useState('')
  const operation=useRef(false)
  const read=useRef<AbortController|undefined>(undefined)
  async function sync(){
    if(!active||history||document.hidden||read.current||operation.current)return
    const controller=read.current=new AbortController()
    try{
      const next=await get<Status>(api,controller.signal)
      if(!controller.signal.aborted){
        set(old=>old?.version===next.version?old:next)
        warn('')
      }
    }catch(e){if(!controller.signal.aborted)warn(errorText(e))}
    finally{if(read.current===controller)read.current=undefined}
  }
  useEffect(()=>{
    void sync()
    return ()=>{read.current?.abort();read.current=undefined}
  },[api,history,active])
  useAutoRefresh(sync,4000,active&&!history,api)
  async function apply(action:string,fields:object={},version=state?.version){
    if(operation.current||!version)return
    operation.current=true;working(action);fail('');note('')
    read.current?.abort();read.current=undefined
    let recheck=false
    try{
      const result=await post<Status>(api,{action,version,...fields,...authority(space)})
      set(result)
      if(action==='commit'){describe('');note('已提交 '+(result.head??'').slice(0,8))}
      else if(['fetch','pull','push'].includes(action))note(action==='fetch'?'已获取远端记录':action==='pull'?'已拉取':'已推送')
      else if(action==='revert')note('已生成反向提交 '+(result.head??'').slice(0,8))
      onChanged()
    }catch(e){fail(errorText(e));recheck=true}
    finally{operation.current=false;working('');if(recheck)void sync()}
  }
  function ask(action:Choice['action'],target?:string) {
    if(!state)return
    type('');choose({action,target,version:state.version})
  }
  function confirm(){
    if(!choice)return
    const {action,target,version}=choice
    const data=action==='branch'?{branch:branch.trim()}:
      action==='switch'||action==='merge'?{branch:target}:action==='push'||action==='pull'?{remote:target}:{}
    choose(undefined)
    void apply(action,data,version)
  }
  const inactive=!!busy||!!warning||!!space&&!space.canWrite
  const local=state?.branch??(state?.head?'游离 '+state.head.slice(0,8):'未提交')
  const remote=state?.remotes.includes(origin)?origin:state?.remotes[0]
  const branches=state?.branches.filter(r=>r.name!==state.branch)??[]
  const restricted=inactive||!!state?.operation
  const staged=state?.changes.filter(f=>f.index&&!f.conflict)??[]
  const modified=state?.changes.filter(f=>f.worktree&&!f.conflict)??[]
  const conflicts=state?.changes.filter(f=>f.conflict)??[]
  const canCommit=!!message.trim()&&!restricted&&!state?.blockedIndex&&!!staged.length
  const shared={api,active:active&&!history,edit,disabled:inactive,version:state?.version??''}
  return <section className="dev-pane dev-git" aria-label="Git 管理">
    <header className="dev-toolbar">
      <div className="switcher">
        <button aria-pressed={!history} onClick={()=>tab(false)}>变更</button>
        <button aria-pressed={history} onClick={()=>tab(true)}>历史</button>
      </div>
      <div className="spacer"/>
      {!history&&state?.available&&space&&<span className="dev-line dev-bound-ref" title={local}>
        <GitBranch size={15}/><span className="truncate">{local}</span></span>}
      {!history&&state?.available&&!space&&<>
        {state.branches.length?<Menu label="切换分支" className="mod-button dev-session-select" filterLabel="查找本地分支"
          choices={state.branches.map(b=>({label:b.name,selected:b.name===state.branch,disabled:restricted||b.name===state.branch,action:()=>ask('switch',b.name)}))}>
          <GitBranch size={15}/><span className="truncate">{local}</span><ChevronsUpDown size={14}/></Menu>:
          <span className="dev-line"><GitBranch size={15}/><span className="truncate">{local}</span></span>}
        <IconButton label="新建分支" icon={Plus} size={16} disabled={restricted} onClick={()=>ask('branch')}/>
        {branches.length>0&&<Menu label="合并分支" className="icon-button" choices={branches.map(b=>({
          label:'合并 '+b.name,disabled:restricted,action:()=>ask('merge',b.name),
        }))}><GitMerge size={16}/></Menu>}
        <IconButton label="撤销最近提交" icon={Undo2} size={16} disabled={restricted||!state.head} onClick={()=>ask('revert')}/>
      </>}
    </header>
    {history?<GitHistory {...props}/>:<>
      {warning&&<p role="alert" className="dev-error">{warning}</p>}
      {error&&<p role="alert" className="dev-error">{error}</p>}
      {!state&&!warning&&<p className="dev-muted">正在读取 Git 工作区…</p>}
      {state&&!state.available&&<div className="dev-empty"><GitBranch size={28}/><p>这个工作目录还没有 Git 仓库。</p>
        {!space&&<button className="mod-button primary" disabled={inactive} onClick={()=>ask('init')}>初始化仓库</button>}</div>}
      {state?.available&&<>
        <div className="dev-line dev-branch-status">
          <small title={state.head??''}>{state.head?.slice(0,8)??'尚无提交'}</small>
          {state.upstream&&<small className="truncate">{state.upstream} · ↑{state.ahead} ↓{state.behind}</small>}
          <span className="spacer"/>
          {!space&&remote&&<>
            <Menu label="选择远端" className="mod-button" choices={state.remotes.map(name=>({
              label:name,selected:remote===name,action:()=>select(name),
            }))}>{remote}<ChevronsUpDown size={13}/></Menu>
            <IconButton icon={CloudDownload} label="获取远端记录" size={15} disabled={restricted} onClick={()=>apply('fetch',{remote})}/>
            <IconButton icon={ArrowDownToLine} label="拉取" size={15} disabled={restricted} onClick={()=>ask('pull',remote)}/>
            <IconButton icon={ArrowUpFromLine} label="推送" size={15} disabled={restricted} onClick={()=>ask('push',remote)}/>
          </>}
        </div>
        {dirty&&<p className="dev-muted">有编辑内容尚未保存，Git 只会读取磁盘文件。</p>}
        {state.operation&&<div className="dev-conflict">
          {state.operation==='other'?'正在变基或拣选，请在终端中处理。':
            space?'此工作树有未完成的 Git 操作，请在对应终端中处理。':<>{state.operation==='merge'?'合并':'撤销'}尚未完成，请解决冲突并暂存。
              <button className="mod-button" disabled={inactive||!!conflicts.length} onClick={()=>ask('continue')}>继续</button>
              <button className="mod-button" disabled={inactive} onClick={()=>ask('abort')}>中止</button></>}
        </div>}
        <div className="dev-git-scroll" data-scroll>
          <Changes {...shared} title="冲突" area="worktree" files={conflicts} apply={paths=>apply('stage',{paths})}/>
          <Changes {...shared} title="已暂存" area="index" files={staged} apply={paths=>apply('unstage',{paths})}/>
          <Changes {...shared} title="未暂存" area="worktree" files={modified} apply={paths=>apply('stage',{paths})}/>
          {!state.changes.length&&!state.hidden&&<div className="dev-empty"><Check size={22}/><p>工作区干净</p></div>}
          {!!state.hidden&&<p className="dev-muted">已省略 {state.hidden} 个受保护或非普通文件。</p>}
        </div>
        {(!space||space.canWrite)&&<footer className="dev-commit">
          <textarea value={message} rows={2} aria-label="提交说明" placeholder="说明这次修改"
            onChange={e=>describe(e.target.value)} onKeyDown={e=>{
              if((e.metaKey||e.ctrlKey)&&e.key==='Enter'&&canCommit){e.preventDefault();void apply('commit',{message})}
            }}/>
          <div className="dev-line">
            <small role="status">{busy?'Git 正在处理…':receipt||'已暂存 '+staged.length+' 个文件'}</small>
            <div className="spacer"/>
            <button className="mod-button primary" title="提交暂存内容 · Ctrl+Enter" disabled={!canCommit}
              onClick={()=>apply('commit',{message})}><GitCommitHorizontal size={16}/>提交</button>
          </div>
        </footer>}
      </>}
    </>}
    {choice&&<Dialog label={labels[choice.action]} className="dev-dialog" dismiss={()=>choose(undefined)}>
      <form onSubmit={e=>{e.preventDefault();confirm()}}>
        {choice.action==='branch'?<label>分支名称<input required value={branch} onChange={e=>type(e.target.value)} placeholder="feature/search"/></label>:
          <p>{choice.action==='init'?'在这个项目目录创建本地 Git 仓库。不会自动提交文件。':
            choice.action==='merge'?'将 '+choice.target+' 合并到 '+local+'。':
            choice.action==='switch'?'从 '+local+' 切换到 '+choice.target+'。':
            choice.action==='revert'?'为 '+state?.head?.slice(0,8)+' 创建反向提交，保留原记录。若这是合并提交，将以合并前当前分支的版本为基准。':
            choice.action==='push'?'将 '+local+' 的提交推送到 '+choice.target+'/'+local+'。':
            choice.action==='pull'?'从 '+choice.target+'/'+local+' 拉取，只允许快进合并。':
            choice.action==='abort'?'放弃本次合并或撤销中的冲突处理，恢复操作前的状态。':'使用暂存的解决结果继续当前操作。'}</p>}
        <footer><button className="mod-button" type="button" onClick={()=>choose(undefined)}>取消</button>
          <button className="mod-button primary" disabled={busy!==''||choice.action==='branch'&&!branch.trim()}>确认{labels[choice.action]}</button>
        </footer>
      </form>
    </Dialog>}
  </section>
}
