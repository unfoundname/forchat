import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

// Keep the inactive document out of the interactive DOM without resetting its component state.
export function LivePage({active,children}:{active:boolean;children:ReactNode}) {
  const [visited,mount]=useState(active)
  const host=useRef<HTMLDivElement>(null)
  const [node]=useState(()=>document.createElement('div'))
  const positions=useRef<Array<[HTMLElement,number,number]>>([])
  useLayoutEffect(()=>{
    // React updates DOM attributes before the outgoing layout cleanup. Hiding
    // in JSX would make every scrollTop read as zero when we take the snapshot.
    const mountPoint=host.current!
    mountPoint.hidden=!active
    if(!active)return
    mount(true)
    node.className='desk-document'
    mountPoint.appendChild(node)
    for(const [el,x,y] of positions.current) {el.scrollLeft=x;el.scrollTop=y}
    return ()=>{
      positions.current=[...node.querySelectorAll<HTMLElement>('[data-scroll], .file-lines, .file-plain, .file-report, .file-photo, .pdf-surface')].map(el=>[el,el.scrollLeft,el.scrollTop])
      node.querySelectorAll('video,audio').forEach(el=>(el as HTMLMediaElement).pause())
      node.remove()
    }
  },[node,active])
  return <div className="desk-mount" ref={host}>{visited&&createPortal(children,node)}</div>
}
