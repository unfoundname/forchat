import { Activity, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

// Keep each tab's component state but suspend its effects when inactive. A
// detached host also keeps hidden dialogs, shortcuts and fullscreen selectors
// from changing layout or receiving input on the page in front.
function Page({visible,children}:{visible:boolean;children:ReactNode}) {
  const slot=useRef<HTMLDivElement>(null)
  const last=useRef<ReactNode>(null)
  const [node]=useState(()=>{
    const host=document.createElement('div')
    host.style.display='contents'
    return host
  })
  const [visited,mount]=useState(false)
  const scrolls=useRef(new Map<Element,[number,number]>())
  useLayoutEffect(()=>{
    if(visible)last.current=children
  },[visible,children])
  useLayoutEffect(()=>{
    if(!visible)return
    slot.current!.appendChild(node)
    mount(true)
    const positions=scrolls.current
    function remember(e:Event) {
      const target=e.target
      if(target instanceof Element&&target.isConnected)
        positions.set(target,[target.scrollLeft,target.scrollTop])
    }
    node.addEventListener('scroll',remember,true)
    const frame=requestAnimationFrame(()=>{
      for(const [el,[x,y]] of positions) {
        if(node.contains(el))el.scrollTo(x,y)
        else positions.delete(el)
      }
    })
    return ()=>{
      cancelAnimationFrame(frame)
      node.removeEventListener('scroll',remember,true)
      node.querySelectorAll('video,audio').forEach(el=>(el as HTMLMediaElement).pause())
      node.remove()
    }
  },[node,visible])
  return <>
    <div ref={slot} style={{display:'contents'}}/>
    {visited&&createPortal(<Activity mode={visible?'visible':'hidden'}>
      {visible?children:last.current}
    </Activity>,node)}
  </>
}

export function WorkspacePages({tabs,active,children}:{
  tabs:{id:string}[];active:string;children:ReactNode
}) {
  // Stable DOM order prevents a tab reorder from remounting a PDF or iframe.
  return <>{tabs.map(t=>t.id).sort().map(id=><Page key={id} visible={id===active}>
    {active===id?children:null}
  </Page>)}</>
}
