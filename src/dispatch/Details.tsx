import { useEffect, useState } from 'react'
import { Check, ChevronRight, CircleAlert, CircleCheck, CircleDashed, CirclePause, CircleStop, Copy, Files, GitBranch, History, ListChecks, Replace, X } from 'lucide-react'
import { definitionOf, showRequirement, workerMenu } from './workerMenu'
import { copyText, menuFor } from '../shared/context'
import type { Run, Worker } from '../data/runs'
import { eventTitles, verdicts, workerHistory } from '../files/runFiles'
import type { FileItem } from '../files/files'
import type { ConversationStore } from '../session/model'
import { repositoryFor } from '../project/changes'
import { Glyph } from '../shared/Glyph'
import { StatusMark, stages } from '../topology/Graph'
import type { Monitor } from './model'
import { IconButton } from '../shared/ui'
import { WorkerFiles } from './WorkerFiles'
import './details.css'

type Props = { monitor: Monitor; store: ConversationStore; openFile: (file: FileItem) => void }

function time(value: number) {
  return new Date(value).toLocaleString('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

function WorkerStatus({run,worker}:{run:Run;worker:Worker}) {
  if(worker.stopped || (worker.state!=='done' && run.status==='stopped')) return <><CircleStop size={15}/>已停止</>
  if(worker.error || (!worker.parent && run.error)) return <><CircleAlert size={15}/>异常</>
  if(worker.state!=='done' && run.status==='paused') return <><CirclePause size={15}/>已暂停</>
  if(worker.state!=='done' && run.status==='queued') return <><CircleDashed size={15}/>排队中</>
  return <><StatusMark state={worker.state}/>{stages[worker.state]}</>
}

type Log = ReturnType<typeof workerHistory>

function WorkerControls({run,worker,store,log,showing}:{run:Run;worker:Worker;store:ConversationStore;log:Log;showing?:number}) {
  const {events,rounds,error}=log
  const historical=showing!==undefined&&showing<rounds
  const repairs=events.filter(event=>event.kind==='retry')
  const repair=repairs.at(-1)
  const active=run.submittedAt!=null && (run.status==='running'||run.status==='paused')
  const controllable=!historical&&active && !!worker.parent && worker.state!=='done'
  const demo=!historical&&run.submittedAt==null && !!worker.error
  const previous=run.retryOf && !worker.parent?store.records.find(r=>r.id===run.retryOf):undefined
  const reason=previous?.error ?? previous?.events?.find(e=>e.kind==='stop'||e.kind==='failure')?.text ?? repair?.text
  return <>
    {(rounds>0 || controllable || !!repair) && <div className="worker-controls">
      {rounds>0 && showing!==rounds && <span>{showing?'当前执行 · ':''}第 {rounds} 轮交付</span>}
      {repair && <span>返修 {repairs.length} 次</span>}
      {(controllable||demo) && <div className="mod-actions">
        {controllable&&!worker.stopped && <button className="mod-button" aria-label="停止 Worker"
          onClick={()=>store.control(run,'stop-worker',worker.id)}><CircleStop size={14}/>停止</button>}
        <button className="mod-button" aria-label="替换 Worker"
          onClick={()=>store.control(run,'replace-worker',worker.id)}><Replace size={14}/>{demo?'预演替换':'替换'}</button>
      </div>}
    </div>}
    {error && !historical && showing!==rounds && <p className="worker-cause" role="status"><b>执行异常</b>{error}</p>}
    {reason && <p className="worker-cause"><b>最近返修原因</b>{reason}</p>}
  </>
}

function Activity({log,checking}:{log:Log;checking:boolean}) {
  const [all,expand]=useState(false)
  const {events,checks}=log
  const seen=events.slice().reverse()
  const history=all?seen:seen.slice(0,3)
  return <>
    {(!!checks.length || checking) && <section className="worker-verdict" aria-label="机器验收">
      <h4>机器验收{checking && <small>检查中</small>}</h4>
      {checks.map((item,i)=>{
        const Icon=item.status==='pass'?CircleCheck:item.status==='fail'?CircleAlert:CircleDashed
        return <div key={i} className="worker-evidence">
          <Icon size={15}/><span>{item.label}</span><small>{verdicts[item.status]}</small>
          {item.detail && <p>{item.detail}</p>}
        </div>
      })}
    </section>}
    {events.length>0 && <details className="worker-activity" open>
      <summary><History size={15}/>最近活动<small>{events.length}</small><ChevronRight size={14}/></summary>
      {history.map((event,i)=><div className="worker-event" key={event.at+'-'+i}>
        <time title={time(event.at)}>{new Date(event.at).toLocaleTimeString('zh-CN',{hour12:false})}</time>
        <span>{eventTitles[event.kind]}{event.delivery!=null && <small>第 {event.delivery} 轮</small>}</span>
          {event.text && <p>{event.text}{event.previousError&&<><br/>原异常 · {event.previousError}</>}</p>}
      </div>)}
      {events.length>3 && <button className="mod-button" onClick={()=>expand(!all)}>
        {all?'收起活动':'展开全部活动'}
      </button>}
    </details>}
  </>
}

export function Details({ monitor, store, openFile }: Props) {
  const { worker, inspect, run } = monitor
  const focus=monitor.focusedIssue
  const [showFiles, setShowFiles] = useState(false)
  if (!worker) return null
  const historical=focus&&focus.delivery<(worker.delivery??1)
  const newest=historical&&monitor.issues.find(row=>row.run.id===run.id&&row.worker?.id===worker.id&&row.delivery===worker.delivery)
  const definitionId = definitionOf(worker)
  const files = store.filesFor(run.id, worker.id)
  return <div className="details" onContextMenu={event=>{
    const selection=window.getSelection()
    const text=selection?.anchorNode && event.currentTarget.contains(selection.anchorNode) ? selection.toString() : ''
    menuFor(event,workerMenu(monitor,worker,[
      ...(text?[{label:'复制所选文本',icon:Copy,action:()=>copyText(text)}]:[]),
      {label:showFiles?'查看执行详情':'查看 Worker 文件',icon:showFiles?History:Files,action:()=>setShowFiles(!showFiles)},
    ]))
  }}>
    <div className="details-title">
      <h2>需求详情</h2><div className="spacer"/>
      <div className="switcher" role="group" aria-label="Worker 详情视图">
        <button aria-pressed={!showFiles} onClick={() => setShowFiles(false)}>执行</button>
        <button aria-pressed={showFiles} aria-label="文件" onClick={() => setShowFiles(true)}>
          文件{files.length > 0 && <small>{files.length}</small>}
        </button>
      </div>
      <IconButton icon={X} label="关闭详情" onClick={() => inspect()}/>
    </div>
    <div className="details-scroll" key={showFiles ? 'files' : 'execution'}>
      <div className="details-type">
        <Glyph glyph={worker.glyph}/>{definitionId ?
          <button className="mod-button" title="查看 Worker 定义" onClick={()=>monitor.openWorkflow(run.workflowId,'workers',definitionId)}>
            <span className="truncate">{worker.name}</span><ChevronRight size={13}/>
          </button> : <span className="truncate">{worker.name}</span>}
        <span className="stage"><WorkerStatus run={run} worker={worker}/></span>
      </div>
      <h3>{worker.task}</h3>
      {focus&&<section className="incident-focus" aria-label="当前异常轮次" key={focus.id}>
        <b>第 {focus.delivery} 轮交付</b>
        <span>{focus.state==='open'?(focus.successor?'重试未通过':'待处理'):focus.state==='resolved'?'已恢复':focus.state==='recovering'?'恢复中':'已停止'}</span>
        <p>{focus.detail}</p>
        {historical&&<button className="focus-current" onClick={()=>newest?monitor.diagnose(run,worker.id,newest.id):monitor.locate(run,worker.id)}>
          查看当前执行<ChevronRight size={13}/>
        </button>}
      </section>}
      <p className="worker-action">{historical?'当前状态 · ':''}{worker.action}</p>
      {showFiles
        ? <WorkerFiles worker={worker} monitor={monitor} store={store} files={files} openFile={openFile}/>
        : <Execution worker={worker} monitor={monitor} store={store}/>}
    </div>
  </div>
}

function Execution({ worker, monitor, store }: { worker: Worker; monitor: Monitor; store: ConversationStore }) {
  const { run, inspect } = monitor
  const repo = repositoryFor(run.project, store.repositories)
  const parent = run.workers.find(w => w.id === worker.parent)
  const log=workerHistory(run,worker)
  const children = run.workers.filter(w => w.parent === worker.id)
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const id = setTimeout(() => setCopied(false), 1600)
    return () => clearTimeout(id)
  }, [copied])
  async function copy() {
    try {
      await navigator.clipboard.writeText(worker.instruction)
      setCopied(true)
    } catch {
      const el = document.getElementById('instruction')
      if (!el || el.textContent !== worker.instruction) return
      const range = document.createRange()
      range.selectNodeContents(el)
      const selection = window.getSelection()
      selection?.removeAllRanges()
      selection?.addRange(range)
      setCopied(document.execCommand('copy'))
    }
  }
  return <>
    <WorkerControls run={run} worker={worker} store={store} log={log} showing={monitor.focusedIssue?.delivery}/>
    <div className="details-subtitle">下发需求原文
      <IconButton icon={copied ? Check : Copy} size={15} label={copied ? '已复制' : '复制需求'} onClick={copy}/>
    </div>
    <p className="instruction" id="instruction">{worker.instruction}</p>
    {!!worker.checks?.length && <details className="execution-checks" open>
      <summary><ListChecks size={16}/>验收条件<small>{worker.checks.length}</small><ChevronRight size={14}/></summary>
      <ul>{worker.checks.map((check, index) => <li key={index}>{check}</li>)}</ul>
    </details>}
    <Activity log={log} checking={!worker.parent && run.phase==='checking'}/>
    <dl>
      <dt>派发者</dt>
      <dd>{parent ? <button onClick={() => inspect(parent.id)}>{parent.name}<ChevronRight size={13}/></button> :
        <button onClick={() => monitor.discuss(run)}>Session<ChevronRight size={13}/></button>}</dd>
      <dt>工作流</dt><dd><button title="查看当前编排" onClick={()=>monitor.openTool('workflows',run.workflowId)}>
        {run.workflow}{run.workflowVersion && <small>v{run.workflowVersion}</small>}<ChevronRight size={13}/>
      </button></dd>
      {run.startedAt != null && <><dt>运行开始</dt><dd>{time(run.startedAt)}</dd></>}
      {run.startedAt == null && run.submittedAt != null && <><dt>提交时间</dt><dd>{time(run.submittedAt)}</dd></>}
      {run.deliveredAt != null && <><dt>运行交付</dt><dd>{time(run.deliveredAt)}</dd></>}
      {repo && <><dt>所属项目</dt><dd><button title={worker.auxiliary?'打开项目':'在项目中查看需求'}
        onClick={() => worker.auxiliary ? monitor.openProject(run.project) : showRequirement(monitor,worker)}>
        {run.project}<ChevronRight size={13}/></button></dd></>}
      {run.branch && <><dt>Git 分支</dt><dd><button onClick={() => monitor.openProject(run.project, run.branch)}>
        <GitBranch size={14}/>{run.branch}<ChevronRight size={13}/></button></dd></>}
    </dl>
    {children.length > 0 && <>
      <div className="details-subtitle">子需求</div>
      {children.map(w => <button className="child-task" key={w.id} onClick={() => inspect(w.id)}
        onContextMenu={e=>menuFor(e,workerMenu(monitor,w))}>
        <StatusMark state={w.state}/><span className="child-task-title">{w.task}</span><ChevronRight size={14}/>
      </button>)}
    </>}
  </>
}
