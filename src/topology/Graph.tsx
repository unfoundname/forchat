import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from 'react'
import { runChoice } from '../session/runtime'
import {
  Check, ChevronDown, ChevronRight, CircleDashed, FolderClosed, Maximize2, Minimize2, Minus,
  Plus, Scan, Activity, ListTree, Network, Search, ChevronsDownUp, ChevronsUpDown, CircleStop, Pause, CircleX, Clock3,
  Route, GitFork, CircleAlert, History,
} from 'lucide-react'
import { Menu, IconButton } from '../shared/ui'
import { useMedia, usePreference } from '../shared/preferences'
import type { Monitor } from '../dispatch/model'
import { instanceState, type InstanceState } from '../data/runs'
import { Glyph } from '../shared/Glyph'
import { layout, type Point } from './layout'
import { branchLayout, indexBranches, problemProjection } from './branches'
import { Locator } from './Locator'
import { menuFor, type ContextAction } from '../shared/context'
import { TaskSessionLink } from '../dispatch/TaskSessionLink'
import { workerMenu } from '../dispatch/workerMenu'
import './graph.css'

export const stages = { running: '运行中', done: '已完成', waiting: '等待中', paused:'已暂停',stopped:'已停止',failed:'未通过',queued:'排队中' }

export function StatusMark({ state }: { state: InstanceState }) {
  const Icon={running:Activity,done:Check,waiting:CircleDashed,paused:Pause,stopped:CircleStop,failed:CircleX,queued:Clock3}[state]
  return <span className={'mark mark-' + state} aria-label={stages[state]}>
    <Icon size={state==='waiting'?15:11} strokeWidth={state==='done'?2.7:2.3}/>
  </span>
}

type Props = { monitor: Monitor; expanded: boolean; live: boolean; onExpand: () => void; dots: boolean; problemIds?:string[] }
const noProblems:string[]=[]

function bound(value: number, overflow: number) {
  return overflow > 0 ? Math.max(-overflow, Math.min(overflow, value)) : 0
}

export function Graph(props: Props) {
  return <Canvas key={props.monitor.run.id} {...props}/>
}

function useCamera() {
  const [manualZoom,setZoom]=useState<number|'fit'>()
  const [manualPan,setOffset]=useState<Point>()
  const [anchor,setAnchor]=useState<string>()
  return {manualZoom,setZoom,manualPan,setOffset,anchor,setAnchor}
}

function Canvas({ monitor, expanded, live, onExpand, dots, problemIds=noProblems }: Props) {
  const { run, worker: current, select, scoped, inspect } = monitor
  const [mode, setMode] = usePreference<'worker'|'task'>('perspective', 'worker')
  // A dispatched run can have any number of siblings or repeated templates,
  // even when the whole tree is smaller than the nine-node example.
  const complete = useMemo(()=>indexBranches(run.workers),[run.workers])
  const issues = useMemo(()=>problemProjection(complete,problemIds),[complete,problemIds])
  const [whole,showWhole]=useState(false)
  const tracing=issues.targets.size>0
  const filtered=tracing&&!whole
  const tree=filtered?issues.tree:complete
  const targets=[...issues.targets]
  const primary=current&&issues.targets.has(current.id)?current.id:targets[0]
  const dynamic = filtered || run.submittedAt != null || !!run.requestId
  const large = dynamic || run.workers.length > 9
  const normalCamera=useCamera()
  const focusCamera=useCamera()
  const {manualZoom,setZoom,manualPan,setOffset,anchor,setAnchor}=filtered?focusCamera:normalCamera
  useLayoutEffect(()=>{if(!tracing)showWhole(false)},[tracing])
  const [open, setOpen] = useState<Set<string>>()
  const [searching, setSearching] = useState(false)
  const [size, setSize] = useState<Point>({ x: 0, y: 0 })
  const [hovered, hover] = useState<string>()
  const [dragging, setDragging] = useState(false)
  const view = useRef<HTMLDivElement>(null)
  const drag = useRef<(Point & { id:number }) | null>(null)
  const reduced = useMedia('(prefers-reduced-motion: reduce)')
  const compact = size.y < 362 || size.x < 740
  const branches = useMemo(() => {
    if (filtered) return new Set(tree.groups)
    const initial = dynamic && run.workers.length <= 9 ? tree.groups :
      size.x < 730 ? [] : tree.roots.flatMap(root =>
        (tree.children.get(root.id) ?? []).map(child => child.id))
    const visible = new Set(open ?? initial)
    for (const id of tree.ancestors(current?.id)) visible.add(id)
    return visible
  },[filtered,open,tree,current?.id,size.x,dynamic,run.workers.length])
  const graph = useMemo(() => large
    ? branchLayout(tree,size,branches,dynamic,filtered)
    : layout(run.workers, size, compact), [large,tree,branches,run.workers,size,compact,dynamic,filtered])
  const fit = Math.min(1, size.x/graph.width, size.y/graph.height) || 1
  const narrow = size.x < 730
  const automatic = Math.max(fit, filtered ? .8 : dynamic ? .88 : narrow ? .96 : large ? .65 : 1)
  const zoom = manualZoom === 'fit' ? fit : manualZoom ?? automatic
  const minZoom = Math.min(.6,fit)
  const originX = (zoom * graph.width - size.x) / 2
  const originY = (zoom * graph.height - size.y) / 2
  const focusId=current&&tree.byId.has(current.id)?current.id:primary
  const focus = graph.vertices.find(v => v.worker.id === (anchor ?? focusId))
  // Tall trees start with the root in view. Anchor at the selected worker
  // after a split or expansion, without displacing a user's subsequent pan.
  const offset = manualPan ?? {
    x: focus ? bound((focus.x - graph.width / 2) * zoom, originX) : 0,
    y: focus ? bound((focus.y - graph.height / 2) * zoom, originY) : narrow || dynamic ? -Math.max(0,originY) : 0,
  }
  function center(value?:number | 'fit', id?:string) {
    setZoom(value)
    setOffset(undefined)
    setAnchor(id)
  }
  function toggle(id:string) {
    const next = new Set(branches)
    if (branches.has(id)) {
      next.delete(id)
      if (tree.ancestors(current?.id).has(id)) inspect()
    } else next.add(id)
    setOpen(next)
    center(undefined, narrow || dynamic ? id : undefined)
  }
  const someOpen = tree.groups.some(id => branches.has(id))
  const allOpen = tree.groups.every(id => branches.has(id))
  function expandAll() { setOpen(new Set(tree.groups)); center() }
  function collapseAll() {
    if (tree.ancestors(current?.id).size > 1) inspect()
    setOpen(new Set())
    center()
  }
  const traceAction={label:filtered?'完整拓扑':'仅异常路径',icon:filtered?GitFork:Route,action:()=>showWhole(filtered)}
  function canvasMenu():ContextAction[] {
    const actions:ContextAction[]=[
      {label:'适应画布',icon:Scan,action:()=>center('fit')},
      {label:expanded?'退出画布专注模式':'放大画布',icon:expanded?Minimize2:Maximize2,action:onExpand},
      {label:mode==='worker'?'需求视角':'Worker 视角',icon:mode==='worker'?ListTree:Network,action:()=>setMode(mode==='worker'?'task':'worker')},
      {label:'定位节点',icon:Search,action:()=>setSearching(true)},
    ]
    if(tracing)actions.push(traceAction)
    if(large && !filtered && tree.groups.length) actions.push(
      {label:'全部展开',icon:ChevronsUpDown,disabled:allOpen,action:expandAll,separator:true},
      {label:'收起分支',icon:ChevronsDownUp,disabled:!someOpen,action:collapseAll})
    return actions
  }
  const activeCamera = useRef(setOffset)
  useLayoutEffect(()=>{activeCamera.current=setOffset},[setOffset])
  useLayoutEffect(() => {
    const target = view.current!
    const observer = new ResizeObserver(([entry]) => {
      const { width: x, height: y } = entry.contentRect
      if (x && y) {
        setSize({ x, y })
        activeCamera.current(undefined)
      }
    })
    observer.observe(target)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    if (focusId) {
      setOffset(undefined)
      setAnchor(undefined)
      if (narrow || dynamic) setZoom(old => old === 'fit' || (old !== undefined && old < .96) ? undefined : old)
    }
  }, [focusId,narrow])
  const updateZoom = (value: number) => setZoom(Math.min(2, Math.max(minZoom, +value.toFixed(2))))
  useEffect(() => {
    const canvas = view.current!
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault()
        setZoom(old => Math.min(2, Math.max(minZoom,(typeof old === 'number' ? old : zoom) - Math.sign(e.deltaY) * .1)))
      } else if ((large || narrow) && originY > .5) {
        const next = bound(offset.y + e.deltaY,originY)
        if (next !== offset.y) {
          e.preventDefault()
          setOffset({x:offset.x, y:next})
        }
      }
    }
    canvas.addEventListener('wheel', onWheel, { passive: false })
    return () => canvas.removeEventListener('wheel', onWheel)
  }, [zoom,minZoom,large,narrow,originY,offset.y,offset.x])
  function constrain(offset: number, length: number, total: number) {
    const excess = total * zoom - length
    return Math.min(Math.max(0,excess) + length * .25, Math.max(Math.min(0,excess) - length * .25, offset))
  }
  const x = constrain(offset.x + originX, size.x, graph.width)
  const y = constrain(offset.y + originY, size.y, graph.height)

  function start(e: ReactPointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || !e.isPrimary) return
    const button = (e.target as Element).closest('button')
    if (button && e.pointerType !== 'touch') return
    drag.current = { id:e.pointerId, x:e.clientX + offset.x, y:e.clientY + offset.y }
    if (!button) {
      e.currentTarget.setPointerCapture(e.pointerId)
      setDragging(true)
    }
  }
  function stop() {
    drag.current = null
    setDragging(false)
  }
  function move(e: ReactPointerEvent<HTMLDivElement>) {
    if (!drag.current || drag.current.id !== e.pointerId) return
    // On touch screens a drag can start on an instance without activating it.
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) {
      if (Math.hypot(e.clientX+offset.x-drag.current.x, e.clientY+offset.y-drag.current.y) < 7) return
      e.currentTarget.setPointerCapture(e.pointerId)
      setDragging(true)
    }
    const dx = originX, dy = originY
    setOffset({
      x: constrain(drag.current.x - e.clientX + dx, size.x, graph.width) - dx,
      y: constrain(drag.current.y - e.clientY + dy, size.y, graph.height) - dy,
    })
  }
  const over = hovered ?? focusId
  const path = tree.ancestors(over)
  if (over) path.add(over)
  return <section className={large||tracing ? 'topology branched' : 'topology'} aria-label="运行拓扑"
    data-problem-view={tracing?filtered?'paths':'full':undefined}>
    <div className="graph-head">
      <Menu label="选择运行任务" className="run-picker" align="left" filterLabel="搜索运行、项目或工作流"
        choices={scoped.map(item => ({ key:item.id,label:runChoice(item,scoped),search:[item.id,item.project,item.workflow,item.branch].join(' '),action: () => select(item), selected: item === run }))}>
        <FolderClosed size={16} className="crumb"/><span className="crumb">{run.project}</span>
        <ChevronRight className="crumb" size={14}/><strong className="truncate">{run.title}</strong><ChevronDown size={15}/>
      </Menu>
      <TaskSessionLink monitor={monitor} run={run}/>
      <div className="spacer"/>
      {(large||tracing) && <div className="branch-tools">
        <span>显示 {graph.vertices.length} / {run.workers.length}</span>
        {tracing&&<button className="trace-view" onClick={traceAction.action} title={traceAction.label}>
          <traceAction.icon size={15}/>{traceAction.label}
        </button>}
        {tracing&&targets.length>1&&<IconButton label="下一处异常" icon={ChevronRight} size={16}
          onClick={()=>inspect(targets[(targets.indexOf(primary)+1)%targets.length])}/>}
        <IconButton icon={Search} label="定位节点" size={16} onClick={() => setSearching(true)}/>
        {large&&!filtered&&!!tree.groups.length && <><IconButton icon={ChevronsUpDown} label="全部展开" size={16} disabled={allOpen}
          onClick={expandAll}/>
        <IconButton icon={ChevronsDownUp} label="收起分支" size={16} disabled={!someOpen}
          onClick={collapseAll}/></>}
      </div>}
      <div className="switcher" role="group" aria-label="拓扑视角">
        <button aria-pressed={mode === 'worker'} aria-label="Worker 视角" onClick={() => setMode('worker')}><Network size={15}/>Worker</button>
        <button aria-pressed={mode === 'task'} aria-label="需求视角" onClick={() => setMode('task')}><ListTree size={15}/>需求</button>
      </div>
      <IconButton label={expanded ? '退出画布专注模式' : '放大画布'} icon={expanded ? Minimize2 : Maximize2}
        onClick={onExpand} size={16}/>
    </div>
    <div className={'graph-view' + (dots ? ' dotted' : '') + (dragging ? ' dragging' : '')}
      onContextMenu={e=>menuFor(e,canvasMenu())}
      ref={view} onPointerDown={start} onPointerMove={move}
      onPointerUp={stop} onPointerCancel={stop}
      onLostPointerCapture={e => { if (e.target === e.currentTarget) stop() }}>
      <div className={'graph-layer' + (compact ? ' compact' : '') + (graph.vertical ? ' vertical' : '')} style={{
        width: graph.width, height: graph.height,
        '--vertical-icon': 'icon' in graph ? graph.icon+'px' : undefined,
        transform: `translate3d(${-x}px,${-y}px,0) scale(${zoom})`,
      } as CSSProperties}>
        <svg className="wires" aria-hidden="true" width={graph.width} height={graph.height}>
          {graph.wires.map(({ worker, d }, i) => <g key={worker.id}
            className={'wire ' + worker.state + (path.has(worker.id) ? ' highlighted' : '')}>
            <path d={d} />
            {worker.state === 'running' && live && !reduced && !('nested' in graph.wires[i]) && <circle key={d} r="2.5">
              <animateMotion path={d} dur={3.8 + (i % 3) * .6 + 's'} begin={-i * .83 + 's'} repeatCount="indefinite" />
            </circle>}
          </g>)}
        </svg>
        {graph.vertices.map(({ worker, x, y, branch }) => {
          const position = {'--x':x+'px','--y':y+'px'} as CSSProperties
          const name = branch||tracing ? complete.labels.get(worker.id) ?? worker.name : worker.name
          const problem=issues.targets.has(worker.id)
          const Marker=worker.error||worker.stopped||run.status==='failed'?CircleAlert:History
          const secondary = name === worker.task ? worker.action : mode === 'worker' ? worker.task : name
          const nodeMenu=()=>workerMenu(monitor,worker,[
            ...(current?.id===worker.id?[{label:'关闭详情',icon:Minimize2,action:()=>inspect()}]:[]),
            ...(!filtered&&branch?.count?[{label:branch.expanded?'收起此分支':'展开此分支',icon:branch.expanded?ChevronsDownUp:ChevronsUpDown,
              action:()=>toggle(worker.id)}]:[]),
          ])
          const vertex = <button
            className={'vertex ' + worker.state} key={worker.id} aria-pressed={current?.id === worker.id}
            data-instance={worker.id} data-parent={worker.parent}
            data-problem={problem||undefined}
            onContextMenu={e=>menuFor(e,nodeMenu())}
            style={branch ? undefined : position}
            onFocus={e => {
              if (e.currentTarget.matches(':focus-visible') &&
                (x * zoom - originX - offset.x < 50 || x * zoom - originX - offset.x > size.x - 50 ||
                y * zoom - originY - offset.y < 30 || y * zoom - originY - offset.y > size.y - 45)) {
                setOffset({ x:(x - graph.width / 2) * zoom, y:(y - graph.height / 2) * zoom })
              }
            }}
            onMouseEnter={() => hover(worker.id)} onMouseLeave={() => hover(undefined)}
            onClick={() => inspect(current === worker ? undefined : worker.id)}
            aria-label={name + '，' + worker.task + '，' + stages[instanceState(run,worker)]+(problem?'，异常位置':'')}
            title={branch ? name + '，' + worker.task + '，' + worker.action : worker.action}>
            <span className="node-art"><Glyph glyph={worker.glyph}/><StatusMark state={instanceState(run,worker)}/></span>
            {branch ? <span className="branch-caption">
              <b className="truncate">{mode === 'worker' ? name : worker.task}</b>
              <small className="truncate">{secondary}</small>
            </span> : <>
              <span className="node-label">{mode === 'worker' ? name : worker.task}</span>
              {!compact && <span className="node-action">{worker.action}</span>}
            </>}
            {problem&&<Marker size={14} className="trace-indicator" aria-hidden="true"/>}
          </button>
          if (!branch) return vertex
          const action = branch.expanded ? '收起' : '展开'
          return <div key={worker.id} className="branch-entry" data-tier={branch.tier} style={{
            ...position, width:branch.width, '--branch-art':branch.icon+'px',
          } as CSSProperties}>
            {vertex}
            {!filtered&&branch.count > 0 && <button className="branch-toggle" aria-expanded={branch.expanded}
              onContextMenu={e=>menuFor(e,nodeMenu())}
              onClick={() => toggle(worker.id)} aria-label={action+worker.task+'分支'}
              title={action + '分支，共 ' + branch.count + ' 个子实例'}>
              <ChevronRight size={13}/>{!branch.expanded && branch.count}
            </button>}
          </div>
        })}
      </div>
    </div>
    <div className="graph-footer">
      <div className="legend"><span className="legend-title">Worker</span>
        {(Object.keys(stages) as InstanceState[]).map(state => {
          const count = (filtered?issues.workers:run.workers).filter(item => instanceState(run,item) === state).length
          return count ? <span key={state}><StatusMark state={state}/>{stages[state]} {count}</span> : null
        })}
      </div>
      <div className="spacer"/>
      <div className="zoom">
        <IconButton label="缩小" icon={Minus} size={15} disabled={zoom <= minZoom} onClick={() => updateZoom(zoom - .1)}/>
        <button className="zoom-percent" title="重置缩放" onClick={() => center(1)}>{Math.round(zoom * 100)}%</button>
        <IconButton label="放大" icon={Plus} size={15} disabled={zoom >= 2} onClick={() => updateZoom(zoom + .1)}/>
        <IconButton label="适应画布" className="fit" icon={Scan} size={16}
          onClick={() => center('fit')}/>
      </div>
    </div>
    {searching && <Locator workers={run.workers} names={complete.labels} dismiss={() => setSearching(false)}
      status={worker=>stages[instanceState(run,worker)]}
      choose={worker => {
        setSearching(false)
        if (filtered&&!tree.byId.has(worker.id)) showWhole(true)
        else if (!filtered&&!graph.vertices.some(v => v.worker === worker)) setOpen(complete.ancestors(worker.id))
        inspect(worker.id)
        center()
      }}/>}
  </section>
}

