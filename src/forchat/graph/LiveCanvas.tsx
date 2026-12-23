import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent } from 'react'
import { Activity, Check, ChevronRight, CircleAlert, CircleDashed, Clock3, Pause, Inbox, Minus, Plus, Scan } from 'lucide-react'
import { branchLayout, indexBranches } from '../../topology/branches'
import { Glyph } from '../../shared/Glyph'
import { IconButton } from '../../shared/ui'
import { menuFor,copyText } from '../../shared/context'
import { type Instance, type Projection, statusName, problem } from './projection'

type Props={
  projection:Projection; workerId?:string; inspect:(id:string)=>void; task:boolean; issueOnly:boolean
  centerToken:number; expanded:Set<string>; expand:(next:Set<string>)=>void; executor:string
}

function Badge({worker,paused}:{worker:Instance;paused:boolean}){
  const Icon=worker.status==='done'?Check:worker.status==='queued'?Clock3:problem(worker)?CircleAlert:
    worker.status==='awaiting_acceptance'?Inbox:paused&&worker.state==='running'?Pause:
    worker.state==='running'?Activity:CircleDashed
  return <span className={'mark mark-'+(problem(worker)?'failed':worker.state)} aria-label={statusName(worker.status)}>
    <Icon size={12}/>
  </span>
}
type Pan={x:number;y:number;id:number}
export function LiveCanvas({projection,workerId,inspect,task,issueOnly,centerToken,expanded,expand,executor}:Props) {
  const {tree,instances}=projection
  const [size,setSize]=useState({x:0,y:0})
  const [scale,change]=useState<number|'fit'>(1)
  const [hovered,hover]=useState<string>()
  const ref=useRef<HTMLDivElement>(null)
  const drag=useRef<Pan|undefined>(undefined)
  const [dragging,grab]=useState(false)
  const filtered=useMemo(()=>{
    if(!issueOnly)return tree
    const ids=new Set<string>()
    for(const w of instances.values())if(problem(w)){
      ids.add(w.id)
      for(const parent of tree.ancestors(w.id))ids.add(parent)
    }
    return indexBranches(projection.workers.filter(w=>ids.has(w.id)))
  },[tree,issueOnly])
  const picture=useMemo(()=>{
    const open=issueOnly?new Set(filtered.groups):new Set(expanded)
    for(const id of filtered.ancestors(workerId))open.add(id)
    return branchLayout(filtered,size,open,true,true)
  },[filtered,size,expanded,workerId,issueOnly])
  const fit=Math.min(1,size.x/picture.width,size.y/picture.height)||1
  const zoom=scale==='fit'?fit:scale
  const viewport=useRef<{x:number;y:number}>({x:0,y:0})
  const focus=useRef('')
  const target=hovered??workerId
  const lineage=tree.ancestors(target)
  const counts=new Map<string,number>()
  for(const w of instances.values())counts.set(w.status,(counts.get(w.status)??0)+1)

  useLayoutEffect(()=>{
    const element=ref.current!
    const ro=new ResizeObserver(([entry])=>{
      const {width:x,height:y}=entry.contentRect
      if(x>0&&y>0)setSize({x,y})
    })
    ro.observe(element)
    return ()=>ro.disconnect()
  },[])
  useLayoutEffect(()=>{
    const element=ref.current!
    if(!element.clientWidth)return
    const identity=[workerId,centerToken,size.x,size.y,zoom,issueOnly].join('/')
    const point=picture.vertices.find(v=>v.worker.id===workerId)
    if(point&&focus.current!==identity) {
      element.scrollLeft=point.x*zoom-size.x/2
      element.scrollTop=point.y*zoom-size.y/2
      focus.current=identity
    }else if(!workerId||zoom===fit) {
      element.scrollLeft=viewport.current.x
      element.scrollTop=viewport.current.y
    }
  },[workerId,centerToken,picture,size,zoom,fit,issueOnly])
  const adjust=(next:number)=>change(Math.max(Math.min(.5,fit),Math.min(2,Math.round(next*100)/100)))
  useEffect(()=>{
    const box=ref.current!
    const wheel=(e:WheelEvent)=>{
      if(!e.ctrlKey&&!e.metaKey)return
      e.preventDefault()
      adjust(zoom-Math.sign(e.deltaY)*.1)
    }
    box.addEventListener('wheel',wheel,{passive:false})
    return ()=>box.removeEventListener('wheel',wheel)
  },[zoom,fit])
  function toggle(id:string) {
    const next=new Set(expanded)
    if(next.has(id)||tree.ancestors(workerId).has(id)){
      next.delete(id)
      if(workerId&&tree.ancestors(workerId).has(id))inspect(id)
    }else next.add(id)
    expand(next)
  }
  function begin(e:PointerEvent<HTMLDivElement>){
    if(e.button||!e.isPrimary||(e.target as Element).closest('button')||e.pointerType==='touch')return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current={id:e.pointerId,x:e.clientX+e.currentTarget.scrollLeft,y:e.clientY+e.currentTarget.scrollTop}
    grab(true)
  }
  function move(e:PointerEvent<HTMLDivElement>){
    const at=drag.current
    if(!at||at.id!==e.pointerId)return
    e.currentTarget.scrollLeft=at.x-e.clientX
    e.currentTarget.scrollTop=at.y-e.clientY
  }
  function release(){drag.current=undefined;grab(false)}
  return <>
    <div ref={ref} className={'graph-view dotted live-graph-scroll'+(dragging?' dragging':'')}
      onPointerDown={begin} onPointerMove={move} onPointerUp={release} onLostPointerCapture={release} onPointerCancel={release}
      onScroll={e=>{viewport.current={x:e.currentTarget.scrollLeft,y:e.currentTarget.scrollTop}}}
      onContextMenu={e=>menuFor(e,[
        {label:'适应画布',icon:Scan,action:()=>change('fit')},
        {label:'重置缩放',action:()=>change(1)},
      ])}>
      {!picture.vertices.length&&<div className="live-empty">{issueOnly?'当前没有异常实例':
        ['finished','cancelled','interrupted'].includes(executor)?'本轮未记录实例':'等待服务返回派发记录'}</div>}
      <div className="live-graph-coordinates" style={{width:picture.width*zoom,height:picture.height*zoom}}>
        <div className="graph-layer" style={{width:picture.width,height:picture.height,transform:'scale('+zoom+')'}}>
          <svg className="wires" aria-hidden="true" width={picture.width} height={picture.height}>
            {picture.wires.map(({worker,d})=><g key={worker.id} data-status={instances.get(worker.id)?.status}
              className={'wire '+worker.state+(target&&(lineage.has(worker.id)||worker.id===target||worker.parent===target)?' highlighted':'')}>
              <path d={d} className="fc-wire-glow"/>
              <path d={d}/>
              <path d={d} className="fc-wire-target" onMouseEnter={()=>hover(worker.id)} onMouseLeave={()=>hover(undefined)}/>
            </g>)}
          </svg>
          {picture.vertices.map(({worker,x,y,branch})=>{
            if(!branch)return null
            const w=instances.get(worker.id)!
            const label=tree.labels.get(w.id)??w.name
            const inspection=w.raw.workKind==='inspection'
            const requirement=typeof w.raw.workTitle==='string'?w.raw.workTitle:w.task
            const title=inspection?'检验':task?requirement||label:label
            const subtitle=inspection?label:task?label:requirement||w.action
            const detail=subtitle===title?w.template:subtitle
            const isOpen=branch.expanded
            const action=isOpen?'收起':'展开'
            const status=statusName(w.status)
            const round=w.delivery?'第 '+w.delivery+' 轮':''
            return <div key={w.id} className="branch-entry" data-tier={branch.tier} style={{
              '--x':x+'px','--y':y+'px',width:branch.width,'--branch-art':branch.icon+'px',
            } as CSSProperties}>
              <button className={'vertex '+w.state} data-instance={w.id} data-parent={w.parent} data-delivery={w.delivery}
                data-template={w.template} data-work-kind={w.raw.workKind as string|undefined} data-worker-status={w.status} data-problem={problem(w)||undefined}
                aria-pressed={workerId===w.id} aria-label={[inspection?'检验':'',label,w.task,status,round].filter(Boolean).join('，')}
                title={[label,w.id,w.task,status,round,w.action].filter(Boolean).join(' · ')}
                onClick={()=>inspect(w.id)} onMouseEnter={()=>hover(w.id)} onMouseLeave={()=>hover(undefined)}
                onFocus={()=>hover(w.id)} onBlur={()=>hover(undefined)}
                onContextMenu={e=>menuFor(e,[
                  {label:'查看实例',action:()=>inspect(w.id)},
                  ...branch.count&&!issueOnly?[{label:action+'此分支',action:()=>toggle(w.id)}]:[],
                  {label:'复制实例编号',action:()=>copyText(w.id),separator:true},
                  ...w.task?[{label:'复制任务',action:()=>copyText(w.task)}]:[],
                ])}>
                <span className="node-art"><Glyph glyph={w.glyph}/><Badge worker={w} paused={executor==='paused'}/></span>
                <span className="branch-caption"><b className="truncate">{title}</b>
                  <small className="truncate"><span className="fc-node-state">{w.raw.replacedBy?'已移交':executor==='paused'&&w.state==='running'?'已暂停':status}</span>
                    {w.delivery&&w.delivery>1?'第 '+w.delivery+' 轮 · ':''}{detail}</small>
                </span>
              </button>
              {!issueOnly&&branch.count>0&&<button className="branch-toggle" aria-expanded={isOpen}
                aria-label={action+label+'分支'} title={action+'分支，共 '+branch.count+' 个子实例'}
                onClick={()=>toggle(w.id)}><ChevronRight size={13}/>{!isOpen&&branch.count}</button>}
            </div>
          })}
        </div>
      </div>
    </div>
    <div className="graph-footer">
      <div className="legend" aria-label="实例状态">
        {[...counts].map(([state,count])=><span key={state} data-state={state}>{statusName(state)} {count}</span>)}
      </div>
      <div className="spacer"/>
      <div className="zoom">
        <IconButton label="缩小" icon={Minus} size={15} disabled={zoom<=Math.min(fit,.5)} onClick={()=>adjust(zoom-.1)}/>
        <button className="zoom-percent" title="重置缩放" onClick={()=>change(1)}>{Math.round(zoom*100)}%</button>
        <IconButton label="放大" icon={Plus} size={15} disabled={zoom>=2} onClick={()=>adjust(zoom+.1)}/>
        <IconButton label="适应画布" className="fit" icon={Scan} size={16} onClick={()=>change('fit')}/>
      </div>
    </div>
  </>
}
