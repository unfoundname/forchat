import { useEffect, useRef, type KeyboardEvent, type PointerEvent } from 'react'
import { flushSync } from 'react-dom'
import { usePreference } from '../shared/preferences'
import './sidebar-order.css'

type Mode='recent'|'name'|'custom'
type Sort = {mode:Mode; saved:Record<string,string[]>; pinned:string[]}
const initial:Sort={mode:'recent',saved:{},pinned:[]}
const clamp=(value:number,min:number,max:number)=>Math.max(min,Math.min(value,max))
const moving=(element:HTMLElement,y:number)=>{element.style.transform='translate3d(0,'+y+'px,0)'}
const animationsAllowed=()=>document.documentElement.dataset.motion!=='reduced' && !matchMedia('(prefers-reduced-motion:reduce)').matches
type Action=(index:number)=>void

// Keep React order stable during a drag. Only the final drop writes to preferences.
function begin(event:PointerEvent<HTMLElement>,from:number,low:number,high:number,project:boolean,apply:Action) {
  if(event.button!==0 || !event.isPrimary || event.metaKey || event.ctrlKey || low===high)return
  const handle=event.currentTarget
  if(event.pointerType==='touch' && !(event.target as Element).closest('.order-grip'))return
  const source=project?handle.closest<HTMLElement>('.project')!:handle
  const parent=source.parentElement!
  const viewport=source.closest<HTMLElement>('.projects')!
  const selector=project?':scope > .project':':scope > .project-run'
  const rows=Array.from(parent.querySelectorAll<HTMLElement>(selector))
  if(rows[from]!==source)return
  const {clientY:start,pointerId}=event
  const scroll=viewport.scrollTop
  const area=viewport.getBoundingClientRect()
  const group=parent.getBoundingClientRect()
  const boxes=rows.map(el=>el.getBoundingClientRect())
  const anchors=rows.map(el=>{
    const rect=(project?el.querySelector('.folder-line')!:el).getBoundingClientRect()
    return rect.top+rect.height/2
  })
  const gap=boxes[1].top-boxes[0].bottom
  const space=boxes[from].height+gap
  let frame=0,started=false,valid=true,target=from,x=event.clientX,y=start
  const controller=new AbortController()
  const signal=controller.signal
  const paint=()=>{
    frame=0
    const delta=y-start+viewport.scrollTop-scroll
    const position=anchors[from]+delta
    valid=x>=area.left-10 && x<=area.right+10 && y>=area.top-10 && y<=area.bottom+10 &&
      (project || (y+viewport.scrollTop-scroll>=group.top && y+viewport.scrollTop-scroll<=group.bottom))
    const next=valid?clamp(anchors.reduce((best,v,i)=>Math.abs(v-position)<Math.abs(anchors[best]-position)?i:best,from),low,high):from
    if(target!==next) {
      target=next
      rows.forEach((row,i)=>{
        if(i!==from)moving(row,from<i && i<=target?-space:target<=i && i<from?space:0)
      })
    }
    source.dataset.drop=valid?'allowed':'blocked'
    moving(source,clamp(delta,boxes[low].top-boxes[from].top-6,boxes[high].bottom-boxes[from].bottom+6))
  }
  const tick=()=>{
    if(!parent.isConnected){finish(false);return}
    const old=viewport.scrollTop
    if(x>=area.left && x<area.right) {
      const direction=Math.max(0,y-area.bottom+38)-Math.max(0,area.top+38-y)
      viewport.scrollTop+=clamp(Math.round(direction*.34),-14,14)
    }
    paint()
    if(old!==viewport.scrollTop)frame=requestAnimationFrame(tick)
  }
  function move(e:globalThis.PointerEvent) {
    if(e.pointerId!==pointerId)return
    y=e.clientY;x=e.clientX
    if(!started) {
      if(Math.abs(y-start)<5)return
      started=true
      if(document.activeElement===handle)handle.blur()
      if(handle.hasPointerCapture(pointerId)===false)handle.setPointerCapture(pointerId)
      viewport.dataset.sorting='true'
      rows.forEach(row=>{row.dataset.sortItem=row===source?'active':'peer'})
    }
    e.preventDefault()
    if(!frame)frame=requestAnimationFrame(tick)
  }
  function finish(commit:boolean) {
    if(signal.aborted)return
    controller.abort()
    cancelAnimationFrame(frame)
    if(!started)return
    if(handle.hasPointerCapture(pointerId))handle.releasePointerCapture(pointerId)
    const animate=animationsAllowed() && parent.isConnected
    const before=animate?rows.map(row=>row.getBoundingClientRect().top):[]
    delete viewport.dataset.sorting
    rows.forEach(row=>{
      row.style.removeProperty('transform')
      delete row.dataset.drop
      delete row.dataset.sortItem
    })
    if(commit && valid && target!==from && parent.isConnected)flushSync(()=>apply(target))
    if(animate) {
      const after=rows.map(row=>row.getBoundingClientRect().top)
      rows.forEach((row,i)=>{
        const offset=before[i]-after[i]
        if(Math.abs(offset)>0.5)row.animate([{transform:'translateY('+offset+'px)'},{transform:'none'}],
          {duration:170,easing:'cubic-bezier(.2,.76,.28,1)'})
      })
    }
    // A pointerup can also dispatch a click after the source node has moved.
    const prevent=(e:MouseEvent)=>{e.stopImmediatePropagation();e.preventDefault()}
    window.addEventListener('click',prevent,{capture:true,once:true})
    window.setTimeout(()=>window.removeEventListener('click',prevent,true),0)
  }
  const cancel=()=>finish(false)
  window.addEventListener('pointermove',move,{signal,passive:false})
  window.addEventListener('pointerup',e=>{
    if(e.pointerId!==pointerId)return
    if(started){y=e.clientY;x=e.clientX;paint()}
    finish(true)
  },{signal})
  window.addEventListener('pointercancel',cancel,{signal})
  window.addEventListener('resize',cancel,{signal})
  window.addEventListener('blur',cancel,{signal})
  window.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&started){e.preventDefault();e.stopImmediatePropagation();cancel()}
  },{signal,capture:true})
  return cancel
}

export function useSidebarOrder() {
  const [state,save]=usePreference<Sort>('sidebar-order',initial)
  const cancel=useRef<(()=>void)|undefined>(undefined)
  useEffect(()=>()=>cancel.current?.(),[])
  function group<T extends {id:string}>(scope:string,items:T[]) {
    const project=scope==='projects'
    const prior=project && state.mode!=='custom'?[]:state.saved[scope]??[]
    const pinned=(id:string)=>state.pinned.includes(scope+':'+id)
    const ranked=new Map(prior.map((id,i)=>[id,i]))
    const ordered=[...items].sort((a,b)=>Number(pinned(b.id))-Number(pinned(a.id))||
      (ranked.get(a.id)??-1)-(ranked.get(b.id)??-1))
    const count=ordered.filter(item=>pinned(item.id)).length
    function at(index:number) {
      const key=scope+':'+ordered[index].id
      const fixed=index<count
      const low=fixed?0:count
      const high=fixed?count-1:ordered.length-1
      function move(to:number) {
        if(index===to||to<low||to>high)return
        const ids=ordered.map(item=>item.id)
        ids.splice(to,0,...ids.splice(index,1))
        save(old=>({...old,mode:project?'custom':old.mode,saved:{...old.saved,[scope]:ids}}))
      }
      function toggle() {
        save(old=>({...old,pinned:fixed?old.pinned.filter(id=>id!==key):[key,...old.pinned]}))
      }
      const bind={
        onPointerDown(e:PointerEvent<HTMLElement>){
          cancel.current?.()
          cancel.current=begin(e,index,low,high,project,move)
        },
        onKeyDown(e:KeyboardEvent<HTMLElement>){
          if(!e.altKey || !['ArrowUp','ArrowDown'].includes(e.key))return
          e.preventDefault()
          e.stopPropagation()
          move(index+(e.key==='ArrowDown'?1:-1))
        },
      }
      return {fixed,toggle,bind,up:index>low?()=>move(index-1):undefined,down:index<high?()=>move(index+1):undefined}
    }
    return {ordered,at}
  }
  return {mode:state.mode,hasCustom:!!state.saved.projects,sort:(mode:Mode)=>save(old=>({...old,mode})),group}
}
type Group=ReturnType<ReturnType<typeof useSidebarOrder>['group']>
export type Position=ReturnType<Group['at']>

