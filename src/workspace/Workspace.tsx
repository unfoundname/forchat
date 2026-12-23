import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { usePreference } from '../shared/preferences'
import './workspace.css'

/** Views supply their own panels. The shell only handles placement and resizing. */
export interface Panel {
  id: string
  content: ReactNode
}

export function Workspace({ header, panels, companion, companionHidden = false, split = 'inspector',sizing }: {
  header: ReactNode; panels: Panel[]; companion?: ReactNode; companionHidden?: boolean; split?: 'inspector' | 'preview' | 'changes' | 'delivery' | 'desk'
  sizing?:{ratio:number;initial:number;change:(value:number)=>void}
}) {
  const ref = useRef<HTMLDivElement>(null)
  const side = useRef<HTMLElement>(null)
  const drag = useRef<{id:number; x:number; width:number; start:number; next:number; frame:number; handle:HTMLDivElement}|undefined>(undefined)
  const initial = sizing?.initial??(split === 'preview' ? 49 : split === 'changes' ? 48 : 32)
  const [saved, save] = usePreference(split + '-width', initial)
  const ratio=sizing?.ratio??saved
  const setRatio=sizing?.change??save
  const clamp = (percent:number) => Math.round(Math.min(55,Math.max(24,percent))*100)/100
  function finish(commit=false) {
    const current=drag.current
    if(!current)return
    drag.current=undefined
    cancelAnimationFrame(current.frame)
    const value=commit?current.next:ratio
    if(side.current)side.current.style.width=value+'%'
    current.handle.setAttribute('aria-valuenow',String(value))
    if(current.handle.hasPointerCapture(current.id))current.handle.releasePointerCapture(current.id)
    if(ref.current)delete ref.current.dataset.resizing
    if(commit)setRatio(value)
  }
  useLayoutEffect(()=>{
    const abort=()=>finish()
    const escape=(event:KeyboardEvent)=>{
      if(event.key!=='Escape'||!drag.current)return
      event.preventDefault()
      event.stopImmediatePropagation()
      finish()
    }
    window.addEventListener('blur',abort)
    window.addEventListener('resize',abort)
    window.addEventListener('keydown',escape,true)
    return ()=>{
      window.removeEventListener('blur',abort)
      window.removeEventListener('resize',abort)
      window.removeEventListener('keydown',escape,true)
      finish()
    }
  },[ratio,companionHidden,!!companion])
  function resize(value:number,animate=false) {
    if(!side.current||drag.current)return
    if(animate&&value!==ratio)side.current.dataset.restoring='true'
    else delete side.current.dataset.restoring
    setRatio(clamp(value))
  }
  return <div className={'workspace ' + split} ref={ref}>
    <main className="surface primary-pane">
      {header}
      <div className="panel-list">
        {panels.map(panel => <div data-panel={panel.id} className="workspace-panel" key={panel.id}>
          {panel.content}
        </div>)}
      </div>
    </main>
    {companion && <>
      <div hidden={companionHidden} className="splitter" role="separator" tabIndex={0} aria-orientation="vertical" aria-label={split === 'desk'?'调整工作台栏宽':split === 'preview' ? '调整预览宽度' : split === 'changes' ? '调整差异宽度' : '调整详情宽度'}
        aria-valuenow={ratio} aria-valuemin={24} aria-valuemax={55}
        onDoubleClick={() => resize(initial,true)}
        title="拖动调整宽度，双击还原"
        onPointerDown={e => {
          if(e.button!==0||!e.isPrimary||drag.current||!side.current||!ref.current)return
          const right=side.current.getBoundingClientRect()
          const width=right.right-ref.current.getBoundingClientRect().left
          if(width<=0)return
          delete side.current.dataset.restoring
          ref.current.dataset.resizing='true'
          drag.current={id:e.pointerId,x:e.clientX,width,start:100*right.width/width,next:ratio,frame:0,handle:e.currentTarget}
          e.currentTarget.setPointerCapture(e.pointerId)
        }}
        onPointerMove={e => {
          const current=drag.current
          if(!current||current.id!==e.pointerId)return
          current.next=clamp(current.start+100*(current.x-e.clientX)/current.width)
          if(!current.frame)current.frame=requestAnimationFrame(()=>{
            current.frame=0
            if(current!==drag.current||!side.current)return
            side.current.style.width=current.next+'%'
            current.handle.setAttribute('aria-valuenow',String(current.next))
          })
        }}
        onPointerUp={e=>{if(drag.current?.id===e.pointerId)finish(true)}}
        onPointerCancel={()=>finish()}
        onLostPointerCapture={()=>finish()}
        onKeyDown={e => {
          if(e.key==='Home')resize(initial,true)
          if (e.key === 'ArrowRight') resize(ratio - 2)
          if (e.key === 'ArrowLeft') resize(ratio + 2)
        }} />
      <aside ref={side} hidden={companionHidden} className="surface companion" style={{ width: ratio + '%' }}
        onTransitionEnd={e=>{if(e.target===e.currentTarget)delete e.currentTarget.dataset.restoring}}>{companion}</aside>
    </>}
  </div>
}
