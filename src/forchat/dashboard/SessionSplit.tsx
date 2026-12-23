import type {CSSProperties,ReactNode} from 'react'
import {usePreference} from '../../shared/preferences'
import {usePanelGesture} from '../../workspace/usePanelDrag'

const initial=58
const clamp=(n:number)=>Math.round(Math.min(82,Math.max(25,n))*10)/10

export function SessionSplit({children,list,showGraph,showList}:{
  children:ReactNode;list:ReactNode;showGraph:boolean;showList:boolean
}){
  const [value,save]=usePreference('dispatch-height',initial)
  const listen=usePanelGesture()
  const split=showGraph&&showList
  return <div className="fc-dispatch-stack" data-split={split} style={{'--graph-height':value+'%'} as CSSProperties}>
    {showGraph&&<div className="fc-dispatch-main" data-scroll>{children}</div>}
    {split&&<div className="fc-dispatch-handle" role="separator" aria-label="调整拓扑和列表高度" tabIndex={0}
      aria-orientation="horizontal" aria-valuemin={25} aria-valuemax={82} aria-valuenow={value}
      title="拖动调整高度，双击还原" onDoubleClick={()=>save(initial)}
      onKeyDown={e=>{
        if(!['Home','ArrowUp','ArrowDown'].includes(e.key))return
        e.preventDefault()
        save(e.key==='Home'?initial:clamp(value+(e.key==='ArrowUp'?-3:3)))
      }}
      onPointerDown={e=>{
        if(e.button!==0||!e.isPrimary)return
        const bar=e.currentTarget,stage=bar.parentElement!
        const bounds=stage.getBoundingClientRect()
        let next=value
        bar.dataset.drag='true'
        listen(e,event=>{
          next=clamp(100*(event.clientY-bounds.top)/bounds.height)
          stage.style.setProperty('--graph-height',next+'%')
        },commit=>{
          delete bar.dataset.drag
          stage.style.setProperty('--graph-height',(commit?next:value)+'%')
          if(commit)save(next)
        })
      }}/>}
    {showList&&list}
  </div>
}
