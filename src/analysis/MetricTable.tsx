import { useLayoutEffect, useRef, useState, type ReactNode, type CSSProperties } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { IconButton } from '../shared/ui'

export function MetricTable({columns,children}:{columns:number;children:ReactNode}) {
  const box=useRef<HTMLDivElement>(null)
  const [size,setSize]=useState(0)
  const [scroll,setScroll]=useState(0)
  useLayoutEffect(()=>{
    const node=box.current!
    const observer=new ResizeObserver(()=>{
      setSize(node.clientWidth)
      setScroll(node.scrollLeft)
    })
    observer.observe(node)
    return ()=>observer.disconnect()
  },[])
  const fixed=size<460?85:108
  const available=size-fixed
  const slots=Math.min(columns,Math.max(1,Math.floor(available/(size<460?110:137))))
  const compact=slots<columns
  const step=available/slots
  const page=Math.min(columns-slots,Math.max(0,Math.round(scroll/step)))
  const shift=(direction:number)=>box.current?.scrollTo({left:step*(page+direction)})
  return <>
    {compact && <div className="cmp-pages">
      <span>左右滑动查看</span><span className="spacer"/>
      <IconButton icon={ChevronLeft} size={14} label="上一列指标" disabled={page===0} onClick={()=>shift(-1)}/>
      <span>{page+1}{slots>1?'–'+(page+slots):''} / {columns}</span>
      <IconButton icon={ChevronRight} size={14} label="下一列指标" disabled={page+slots>=columns} onClick={()=>shift(1)}/>
    </div>}
    <div className="cmp-table-scroll" ref={box} onScroll={e=>setScroll(e.currentTarget.scrollLeft)}
      style={compact&&size?{'--cmp-corner':fixed+'px','--cmp-width':fixed+step*columns+'px'} as CSSProperties:undefined}
      data-paged={compact&&size>0} tabIndex={compact?0:undefined} aria-label="指标对比表">
      {children}
    </div>
  </>
}

