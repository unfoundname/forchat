import { useEffect, useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { place, weightsFor, type Arrangement, type PanelId, type Side } from './layoutModel'

type Drop={side:Side;index:number}
const reduced=()=>document.documentElement.dataset.motion==='reduced'||matchMedia('(prefers-reduced-motion:reduce)').matches
const slots=(column:HTMLElement)=>[...column.querySelectorAll<HTMLElement>(':scope > [data-slot]')]

/** Move a single lightweight marker during the gesture; avoid remounting editors
 * or rewriting preferences until the pointer is released. */
export function usePanelGesture() {
  const active=useRef<AbortController|null>(null)
  useEffect(()=>()=>active.current?.abort(),[])
  function listen(e:ReactPointerEvent<HTMLElement>,paint:(event:PointerEvent)=>void,finish:(commit:boolean)=>void) {
    e.preventDefault()
    active.current?.abort()
    const ctrl=new AbortController()
    active.current=ctrl
    const {signal}=ctrl
    let save=false,frame=0
    const handle=e.currentTarget
    const pointer=e.pointerId
    handle.setPointerCapture(pointer)
    signal.addEventListener('abort',()=>{
      cancelAnimationFrame(frame)
      if(handle.hasPointerCapture(pointer))handle.releasePointerCapture(pointer)
      active.current=null
      finish(save)
    },{once:true})
    window.addEventListener('pointermove',event=>{
      if(event.pointerId!==pointer)return
      cancelAnimationFrame(frame)
      frame=requestAnimationFrame(()=>paint(event))
    },{signal})
    window.addEventListener('pointerup',event=>{
      if(event.pointerId!==pointer)return
      paint(event)
      save=true
      ctrl.abort()
    },{signal})
    const abort=()=>ctrl.abort()
    window.addEventListener('pointercancel',abort,{signal})
    window.addEventListener('blur',abort,{signal})
    window.addEventListener('resize',abort,{signal})
    handle.addEventListener('lostpointercapture',abort,{signal})
    window.addEventListener('keydown',event=>{
      if(event.key==='Escape'){event.preventDefault();event.stopImmediatePropagation();abort()}
    },{capture:true,signal})
  }
  return listen
}

export function usePanelDrag(layout:Arrangement,commit:(value:Arrangement)=>void) {
  const listen=usePanelGesture()
  function grab(e:ReactPointerEvent<HTMLElement>,id:PanelId) {
    if(e.button!==0||!e.isPrimary)return
    const root=e.currentTarget.closest<HTMLElement>('.workspace.desk')!
    const panel=e.currentTarget.closest<HTMLElement>('[data-slot]')!
    const columns=[...root.querySelectorAll<HTMLElement>('[data-desk-column]')]
    const marker=document.createElement('div')
    marker.className='desk-drop-line'
    const label=document.createElement('div')
    label.className='desk-drag-label'
    label.textContent=panel.querySelector('h2')?.textContent??id
    const origin={x:e.clientX,y:e.clientY}
    let target:Drop|undefined
    listen(e,event=>{
      const {clientX:x,clientY:y}=event
      if(!label.isConnected&&Math.hypot(x-origin.x,y-origin.y)<5)return
      if(!label.isConnected){
        document.body.append(marker,label)
        root.dataset.moving='true'
        panel.dataset.moving='true'
      }
      label.style.transform='translate3d('+Math.min(innerWidth-label.offsetWidth-6,x+12)+'px,'+Math.min(innerHeight-label.offsetHeight-6,y+12)+'px,0)'
      const next=columns.find(col=>{
        const r=col.getBoundingClientRect()
        return x>=r.left&&x<=r.right&&y>=r.top-8&&y<=r.bottom+8
      })
      target=undefined
      marker.hidden=!next
      if(!next)return
      const side=Number(next.dataset.deskColumn) as Side
      const bounds=next.getBoundingClientRect()
      const list=slots(next)
      const rects=list.map(el=>el.getBoundingClientRect())
      let index=rects.findIndex(r=>y<(r.top+r.bottom)/2)
      if(index<0)index=list.length
      target={side,index}
      const top=Math.max(bounds.top+2,Math.min(bounds.bottom-5,(rects[index]?.top??rects.at(-1)!.bottom)-2))
      marker.style.width=Math.max(20,bounds.width-26)+'px'
      marker.style.transform='translate3d('+(bounds.left+13)+'px,'+top+'px,0)'
      if(y>bounds.bottom-35)next.scrollTop+=13
      if(y<bounds.top+35)next.scrollTop-=13
    },save=>{
      marker.remove();label.remove()
      delete root.dataset.moving;delete panel.dataset.moving
      if(!save||!target)return
      const next=place(layout,id,target.side,target.index)
      if(JSON.stringify(next.columns)===JSON.stringify(layout.columns))return
      const before=new Map(columns.flatMap(col=>slots(col)).map(el=>[el.dataset.slot,el.getBoundingClientRect()]))
      commit(next)
      if(reduced())return
      requestAnimationFrame(()=>{
        for(const el of root.querySelectorAll<HTMLElement>('[data-slot]')) {
          const prev=before.get(el.dataset.slot)
          if(!prev)continue
          const rect=el.getBoundingClientRect()
          const dx=prev.left-rect.left,dy=prev.top-rect.top
          if(Math.abs(dx)+Math.abs(dy)<2)continue
          el.animate([{transform:'translate('+dx+'px,'+dy+'px)',opacity:.72},{transform:'translate(0,0)',opacity:1}],
            {duration:175,easing:'cubic-bezier(.2,.8,.35,1)'})
        }
      })
    })
  }
  function size(e:ReactPointerEvent<HTMLElement>,a:PanelId,b:PanelId) {
    if(e.button!==0||!e.isPrimary)return
    const divider=e.currentTarget
    const above=divider.previousElementSibling as HTMLElement
    const below=divider.nextElementSibling as HTMLElement
    const height=above.clientHeight+below.clientHeight
    const initialHeight=above.clientHeight
    const initialY=e.clientY
    const min=Math.min(height/2,parseFloat(getComputedStyle(above).minHeight)||152)
    let next:Arrangement|undefined
    divider.dataset.active='true'
    listen(e,event=>{
      const target=Math.min(height-min,Math.max(min,initialHeight+event.clientY-initialY))
      next=weightsFor(layout,a,b,target/height)
      above.style.flexGrow=String(next.weights[a])
      below.style.flexGrow=String(next.weights[b])
    },save=>{
      delete divider.dataset.active
      if(save&&next)commit(next)
      else {above.style.flexGrow=String(layout.weights[a]??1);below.style.flexGrow=String(layout.weights[b]??1)}
    })
  }
  return {grab,size}
}
