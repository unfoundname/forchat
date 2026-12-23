import { TaskSessionLink } from './TaskSessionLink'
import { useEffect, useState } from 'react'
import { ArrowDownNarrowWide, ArrowUpNarrowWide, ChevronDown, Folder, ListFilter,
  CircleAlert, CircleStop, Clock3, MessageSquareReply, Pause, CircleCheck, Inbox,
  type LucideIcon, GitPullRequest, Feather, PanelsTopLeft, BookOpenText, Wrench } from 'lucide-react'
import { type Run } from '../data/runs'
import { clock, labels, type Filter, type Monitor } from './model'
import { Menu } from '../shared/ui'
import { runCommands, runChoices, RunCommands, Instruction } from './RunCommands'
import { menuFor } from '../shared/context'
import { useListSetting, useReadingPosition } from './listMemory'

const started = Date.now()
const runIcons: Record<string, LucideIcon> = {
  '全栈开发': GitPullRequest, '小说创作': Feather, '前端优化': PanelsTopLeft,
  '文献整理': BookOpenText, '问题修复': Wrench, '角色塑造': Feather,
}
const statusIcons:Partial<Record<Run['status'],LucideIcon>>={
  review:Inbox, done:CircleCheck, paused:Pause, failed:CircleAlert,
  queued:Clock3, stopped:CircleStop, feedback:MessageSquareReply,
}

function elapsedAt(run:Run,now:number) {
  return run.elapsed+(run.submittedAt==null&&run.status==='running'?Math.max(0,Math.floor((now-started)/1000)):0)
}

function Elapsed({ run, now, mixed }: { run: Run; now:number; mixed:boolean }) {
  const status=run.status==='running' && run.phase==='checking'?'机器检查':mixed?labels[run.status]:undefined
  const elapsed=elapsedAt(run,now)
  if(run.status==='queued')return <span className="elapsed">{run.position?'排队第 '+run.position+' 位':'排队中'}</span>
  return <span className="elapsed">{clock(elapsed)}{status&&<small>{status}</small>}</span>
}

const filters: Filter[] = ['running', 'review', 'done', 'all']
const secondary: Filter[] = ['queued','paused','failed','stopped','feedback']
export function RunList({ monitor, live, focusGraph, listOnly }: { monitor: Monitor; live: boolean; focusGraph: () => void; listOnly:boolean }) {
  const { project, scopeTo, filtered, filterBy, scoped, filter, select, run } = monitor
  const [sort, setSort] = useListSetting<'recent'|'long'|'short'>(monitor.pageId+'/sort','recent')
  const [time,setTime]=useState(Date.now)
  const ticking=live&&filtered.some(r=>r.submittedAt==null&&r.status==='running')
  useEffect(()=>{
    if(!ticking)return
    const tick=()=>{if(!document.hidden)setTime(Date.now())}
    tick()
    const timer=window.setInterval(tick,1000)
    document.addEventListener('visibilitychange',tick)
    return ()=>{window.clearInterval(timer);document.removeEventListener('visibilitychange',tick)}
  },[ticking])
  const now=monitor.asOf??time
  const [target,ask]=useState<string>()
  const messageTarget=monitor.store.records.find(r=>r.id===target)
  const extra=secondary.filter(status=>scoped.some(item=>item.status===status))
  const activeExtra=extra.includes(filter)
  const items = [...filtered]
  const byId=new Map(scoped.map(item=>[item.id,item]))
  if (sort !== 'recent') items.sort((a,b) => (sort==='long'?-1:1)*(elapsedAt(a,now)-elapsedAt(b,now)))
  const rows=useReadingPosition(JSON.stringify([monitor.pageId,project,filter,sort]),JSON.stringify(items.map(item=>item.id)),run.id)
  const hasActions=items.some(item=>item.submittedAt!=null && ['running','paused','failed','stopped'].includes(item.status))
  return <section className="run-section" data-controls={hasActions} data-list-only={listOnly} aria-label="任务列表">
    <div className="run-toolbar">
      <div className="list-tabs" role="group" aria-label="运行状态">
        {filters.map(tab => {
          const count = tab === 'all' ? scoped.length : scoped.filter(item => item.status === tab).length
          return <button key={tab} disabled={!count} onClick={() => filterBy(tab)}
            aria-pressed={filter === tab} className={'list-tab tab-' + tab}>{labels[tab]}<span>{count}</span></button>
        })}
        {extra.length>0 && <Menu label="更多运行状态" className={'list-tab more-status'+(activeExtra?' current':'')} align="left"
          choices={extra.map(status=>({
            label:labels[status]+'　'+scoped.filter(item=>item.status===status).length,
            selected:filter===status,action:()=>filterBy(status),
          }))}>
          {activeExtra?labels[filter]:extra.length===1?labels[extra[0]]:'更多'}
          <span>{scoped.filter(item=>activeExtra?item.status===filter:extra.includes(item.status)).length}</span><ChevronDown size={13}/>
        </Menu>}
      </div>
      <div className="spacer" />
      <Menu label="按项目筛选" className="project-select" filterLabel="搜索项目名称"
        choices={['', ...monitor.projects].map(value => ({
          label: value || '全部项目', selected: value === (project || ''), action: () => scopeTo(value || undefined),
        }))}>
        <Folder size={15}/><span>{project || '全部项目'}</span><ChevronDown size={14}/>
      </Menu>
      <Menu label="运行排序" className="icon-button" choices={[
        { label: '默认排序', selected: sort === 'recent', icon: ListFilter, action: () => setSort('recent') },
        { label: '耗时从长到短', selected: sort === 'long', icon: ArrowDownNarrowWide, action: () => setSort('long') },
        { label: '耗时从短到长', selected: sort === 'short', icon: ArrowUpNarrowWide, action: () => setSort('short') },
      ]}><ListFilter size={17}/></Menu>
    </div>
    <div className="run-grid run-labels">
      <span>运行任务</span><span className="col-project">项目</span><span className="col-flow">工作流</span>
      <span className="col-action">主控动态</span><span>{filter==='queued'?'项目队列':'运行时长'}</span>
    </div>
    <div className="run-items" key={filter + (project ?? '')} ref={rows}>
      {items.map(item => {
        const ahead=item.queuedBehind && byId.get(item.queuedBehind)
        const update = ahead ? '等待「'+ahead.title+'」结束' : item.error || item.workers.find(worker=>!worker.parent)?.action || labels[item.status]
        const Icon = statusIcons[item.status] ?? runIcons[item.workflow] ?? GitPullRequest
        const commands=runCommands(item,monitor,ask)
        const choices=runChoices(item,monitor,commands,focusGraph)
        return <div key={item.id} data-reading-key={item.id} className={'run-line' + (item === run ? ' current' : '')}
          onContextMenu={e=>menuFor(e,choices)}>
          <button className="run-grid run-button" onClick={() => ['review','feedback'].includes(item.status) ? monitor.discuss(item) : select(item)}
            title={[item.title,labels[item.status],update].join(' · ')} aria-pressed={item === run}>
            <span className="run-title"><Icon size={17}/><span className="truncate">{item.title}</span></span>
            <span className="col-project truncate">{item.project}</span>
            <span className="col-flow truncate">{item.workflow}</span>
            <span className="col-action truncate" title={update}>{update}</span>
            <Elapsed run={item} now={now} mixed={filter==='all'}/>
          </button>
          {listOnly&&<TaskSessionLink monitor={monitor} run={item} inline/>}
          <RunCommands item={item} commands={commands} choices={choices}/>
        </div>
      })}
    </div>
    {messageTarget && <Instruction run={messageTarget} monitor={monitor} close={()=>ask(undefined)}/>}
  </section>
}
