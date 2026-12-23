import {
  useEffect, useId, useLayoutEffect, useMemo, useRef, useState,
  type CSSProperties, type PointerEvent as ReactPointerEvent,
} from 'react'
import { Crown, Minus, Plus, Repeat2, RotateCcw, Scan } from 'lucide-react'
import { Glyph } from '../shared/Glyph'
import { IconButton } from '../shared/ui'
import { menuFor, type ContextAction } from '../shared/context'
import { usePreference } from '../shared/preferences'
import type { Definition, Workflow } from './types'
import { buildGraph, connected, place, routes, within, type Point, type Positions } from './designLayout'
import './canvas.css'

interface Props {
  flow: Workflow
  workers: Definition[]
  capacityText?: string
  selected?: string
  onSelect: (id:string) => void
  dots: boolean
  nodeActions:(worker:Definition)=>ContextAction[]
  linkActions:(source:Definition,target:Definition)=>ContextAction[]
  canvasActions:ContextAction[]
}

type Camera = { zoom: number; pan: Point }
type Gesture = { pointer:number; start:Point; origin:Point; node?:string; next?:Point }
const zero:Point = { x:0, y:0 }
const clamp = (v:number, extent:number) => Math.max(-extent,Math.min(extent,v))

export function DesignCanvas(props:Props) {
  return <Plane key={props.flow.id} {...props}/>
}

function Plane({ flow, workers, selected, onSelect, dots, nodeActions, linkActions, canvasActions,capacityText }:Props) {
  const holder = useRef<HTMLDivElement>(null)
  const [size,setSize] = useState(zero)
  const [camera,setCamera] = useState<Camera>()
  const [hover,setHover] = useState<string>()
  const [moving,setMoving] = useState<{id?:string; position:Point}>()
  const gesture = useRef<Gesture | undefined>(undefined)
  const dragged = useRef(false)
  const marker = useId().replace(/:/g,'')
  const [saved,save] = usePreference<{wide?:Positions; tall?:Positions}>('workflow.positions.'+flow.id, {})
  const graph = useMemo(() => buildGraph(flow,workers), [flow,workers])
  const layout = useMemo(() => place(graph.columns,size,graph.loops.size>0),[graph,size])
  const orientation = layout.vertical ? 'tall' : 'wide'
  const overrides = saved[orientation]
  const positions:Positions = {}
  for (const [id,p] of Object.entries(layout.points)) {
    const fixed = overrides?.[id]
    positions[id] = fixed ? within(layout,{x:fixed.x*layout.width,y:fixed.y*layout.height}) : p
  }
  const fit = Math.min(1,size.x/layout.width,size.y/layout.height) || 1
  // A short split pane should reveal the selected definition at reading size.
  // Fitting the entire diagram is still available as an explicit action.
  const narrow = size.x < 730
  const zoom = camera?.zoom ?? (narrow ? Math.max(.96,fit) : fit)
  function anchor(scale:number) {
    const point = positions[selected ?? flow.root]
    if (!narrow || !point) return zero
    return {
      x:clamp((layout.width/2-point.x)*scale, Math.max(0,(layout.width*scale-size.x)/2)),
      y:clamp((layout.height/2-point.y-layout.label/2)*scale, Math.max(0,(layout.height*scale-size.y)/2)),
    }
  }
  const pan = camera?.pan ?? anchor(zoom)
  if (moving?.id) positions[moving.id] = moving.position
  const left = (size.x-layout.width*zoom)/2 + pan.x
  const top = (size.y-layout.height*zoom)/2 + pan.y
  const focus = hover ?? selected
  const parents = connected(focus,graph.parents)
  const children = connected(focus,graph.children)

  // Keep part of the diagram in reach even after a very long drag.
  function limit(p:Point, scale:number) {
    return {
      x:clamp(p.x, Math.max(size.x*.3, layout.width*scale/2 - 40)),
      y:clamp(p.y, Math.max(size.y*.3, layout.height*scale/2 - 40)),
    }
  }
  function changeZoom(value:number, center=zero) {
    if (gesture.current) return
    const next = Math.min(2.4,Math.max(Math.min(.4,fit), +value.toFixed(3)))
    setCamera({zoom:next,pan:limit({
      x:center.x-(center.x-pan.x)*next/zoom,
      y:center.y-(center.y-pan.y)*next/zoom,
    }, next)})
  }
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const {width:x,height:y} = entry.contentRect
      if (!x || !y) return
      setSize({x,y})
      setCamera(undefined)
      setMoving(undefined)
      gesture.current = undefined
    })
    observer.observe(holder.current!)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    if (narrow && selected) setCamera(undefined)
  }, [narrow, selected])
  useEffect(() => {
    const view = holder.current!
    function wheel(e:WheelEvent) {
      if (!e.ctrlKey && !e.metaKey) {
        const edge = (layout.height*zoom-size.y)/2
        if (!narrow || edge <= 0 || gesture.current) return
        const y = clamp(pan.y-e.deltaY,edge)
        if (y !== pan.y) {
          e.preventDefault()
          setCamera({ zoom,pan:{ x:pan.x,y } })
        }
        return
      }
      e.preventDefault()
      const rect = view.getBoundingClientRect()
      changeZoom(zoom-Math.sign(e.deltaY)*.1, {x:e.clientX-rect.left-size.x/2,y:e.clientY-rect.top-size.y/2})
    }
    view.addEventListener('wheel',wheel,{passive:false})
    return () => view.removeEventListener('wheel',wheel)
  })

  function start(e:ReactPointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || !e.isPrimary) return
    const button = (e.target as Element).closest<HTMLButtonElement>('[data-definition]')
    const node = button?.dataset.definition
    dragged.current = false
    gesture.current = {
      node, pointer:e.pointerId,
      start:{x:e.clientX,y:e.clientY}, origin:node ? positions[node] : pan,
    }
    const target = button ?? e.currentTarget
    target.setPointerCapture(e.pointerId)
  }
  function move(e:ReactPointerEvent<HTMLDivElement>) {
    const g = gesture.current
    if (!g || g.pointer !== e.pointerId) return
    const dx = e.clientX-g.start.x, dy = e.clientY-g.start.y
    if (!dragged.current && Math.hypot(dx,dy)<5) return
    dragged.current = true
    setHover(g.node)
    if (g.node) {
      const next = within(layout,{x:g.origin.x+dx/zoom,y:g.origin.y+dy/zoom})
      if (Object.entries(positions).some(([id,p]) => id !== g.node &&
        Math.abs(next.x-p.x)<(layout.vertical ? 94 : 114) && Math.abs(next.y-p.y)<layout.icon+layout.label+4)) return
      g.next = next
      setMoving({id:g.node,position:next})
    } else {
      const next = limit({x:g.origin.x+dx,y:g.origin.y+dy},zoom)
      setMoving({position:next})
      setCamera({zoom,pan:next})
    }
  }
  function end(e:ReactPointerEvent<HTMLDivElement>) {
    const g = gesture.current
    if (g?.pointer !== e.pointerId) return
    if (e.type === 'pointerup' && g.node && g.next) {
      const adjusted = {x:g.next.x/layout.width,y:g.next.y/layout.height}
      save({...saved,[orientation]:{...overrides,[g.node]:adjusted}})
      setCamera({zoom,pan})
    }
    setMoving(undefined)
    gesture.current = undefined
    if (dragged.current) setHover(undefined)
  }
  const count = Object.keys(positions).length
  function resetLayout() {
    save({...saved,[orientation]:undefined})
    setCamera(undefined)
  }
  function fitCanvas() { setCamera({zoom:fit,pan:zero}) }
  return <section className="design-canvas" aria-label="工作流编排画布">
    <div className={'dc-view'+(dots?' dc-dots':'')+(moving?' dc-drag':'')} ref={holder}
      onContextMenu={e=>menuFor(e,[
        ...canvasActions,
        {label:'适应画布',icon:Scan,separator:true,action:fitCanvas},
        {label:'恢复自动布局',icon:RotateCcw,disabled:!overrides&&!camera,action:resetLayout},
      ])}
      onPointerDown={start} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
      onLostPointerCapture={end}>
      <div className={'dc-plane'+(layout.compact?' dc-compact':'')+(layout.vertical?' dc-vertical':'')}
        style={{width:layout.width,height:layout.height,'--dc-icon':layout.icon+'px',
          transform:`translate3d(${left}px,${top}px,0) scale(${zoom})`} as CSSProperties}>
        <svg className="dc-paths" aria-hidden="true" width={layout.width} height={layout.height}>
          <defs>
            {['normal','medium','active','quiet'].map(level =>
              <marker key={level} id={marker+level} markerWidth="9" markerHeight="10" orient="auto"
                refX="7" refY="5" markerUnits="userSpaceOnUse">
                <path className={'dc-arrow dc-'+level} d="M1 1.5 7 5 1 8.5"/>
              </marker>)}
          </defs>
          {routes(graph,layout,positions).map(({from,to,d}) => {
            const level = !focus ? (from===to?'medium':'normal') : from === focus || to === focus ? 'active' :
              parents.has(to) || children.has(from) ? 'medium' : 'quiet'
            return <g key={from+'/'+to} className="dc-link" onContextMenu={e=>
              menuFor(e,linkActions(graph.byId.get(from)!, graph.byId.get(to)!))}>
              <path className={'dc-wire dc-'+level} d={d}
                data-from={from} data-to={to} data-self={from===to || undefined} markerEnd={`url(#${marker+level})`}/>
              <path d={d} className="dc-link-target"/>
            </g>
          })}
        </svg>
        {Object.entries(positions).map(([id,p]) => {
          const w = graph.byId.get(id)!
          const root = id === flow.root
          const repeat = graph.loops.has(id)
          return <button key={id} data-definition={id} className={'dc-node'+(root?' dc-root':'')}
            style={{left:p.x,top:p.y}} title={(root?'主控 · ':'')+w.name+' · '+w.description+(repeat?' 可自派发'+(flow.maxDepth!=null?'，最大深度 '+flow.maxDepth:''):'')}
            aria-label={w.name} aria-pressed={id === selected}
            onContextMenu={e=>menuFor(e,[
              ...nodeActions(w),
              ...(overrides?.[id]?[{label:'还原节点位置',icon:RotateCcw,separator:true,action:()=>{
                const next={...overrides}
                delete next[id]
                save({...saved,[orientation]:Object.keys(next).length ? next : undefined})
              }}]:[]),
            ])}
            onMouseEnter={() => { if (!gesture.current) setHover(id) }}
            onMouseLeave={() => { if (!gesture.current) setHover(undefined) }}
            onFocus={e => {
              if (!e.currentTarget.matches(':focus-visible')) return
              const x = left+p.x*zoom, y = top+p.y*zoom
              if (x < 58 || x > size.x-58 || y < 33 || y > size.y-55) {
                setCamera({zoom,pan:limit({x:(layout.width/2-p.x)*zoom,y:(layout.height/2-p.y)*zoom},zoom)})
              }
            }}
            onClick={e => {
              if (!dragged.current || e.detail === 0) onSelect(id)
              dragged.current = false
            }}>
            <span className="dc-art">
              <Glyph glyph={w.glyph}/>
              {root && <span className="dc-crown" aria-label="主控"><Crown size={12}/></span>}
            </span>
            <span className="dc-name truncate">{w.name}</span>
            {repeat && <span className="dc-repeat"><Repeat2 size={13}/>{flow.maxDepth!=null?'自派发至深度 '+flow.maxDepth:'可自派发'}</span>}
          </button>
        })}
      </div>
    </div>
    <div className="dc-footer">
      <span>{count} 个 Worker 模板</span>
      <span className="dc-edges">{graph.edges.length} 条派发关系</span>
      {capacityText?<span className="dc-cap truncate" title={capacityText}>{capacityText}</span>:
        !!flow.maxWorkers&&<span className="dc-cap">最多 {flow.maxWorkers} 个实例</span>}
      <span className="spacer"/>
      <IconButton icon={RotateCcw} label="恢复自动布局" size={15} className="dc-auto"
        disabled={!overrides && !camera} onClick={resetLayout}/>
      <IconButton icon={Minus} label="缩小" size={15} disabled={zoom<=Math.min(.4,fit)} onClick={() => changeZoom(zoom-.1)}/>
      <button className="dc-percent" title="重置缩放" onClick={() => setCamera({zoom:1,pan:anchor(1)})}>
        {Math.round(zoom*100)}%
      </button>
      <IconButton icon={Plus} label="放大" size={15} disabled={zoom>=2.4} onClick={() => changeZoom(zoom+.1)}/>
      <IconButton icon={Scan} label="适应画布" size={16} className="dc-fit" onClick={fitCanvas}/>
    </div>
  </section>
}

