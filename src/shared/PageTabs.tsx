import { type LucideIcon, ArrowLeft, ArrowRight, ChevronDown, Columns2, PanelRightClose, Pin, Plus, RotateCcw, X } from 'lucide-react'
import { useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react'
import { menuFor, type ContextAction } from './context'
import { Menu } from './ui'
import './PageTabs.css'

export type PageTab={id:string;title:string;icon?:LucideIcon;hint?:string;pinned?:boolean}

export interface PageTabsProps {
  label:string
  tabs:PageTab[]
  active:string
  select:(id:string)=>void
  close:(id:string)=>void
  reorder:(ids:string[])=>void
  add?:()=>void
  menu?:(id:string)=>ContextAction[]
  className?:string
  addLabel?:string
  closeMany?:(ids:string[])=>void
  reopen?:()=>void
}

function moved(ids:string[],from:number,to:number) {
  const next=ids.slice()
  next.splice(to,0,...next.splice(from,1))
  return next
}

const reduced=()=>document.documentElement.dataset.motion==='reduced'||matchMedia('(prefers-reduced-motion: reduce)').matches

type Drag={
  pointer:number
  anchor:number
  cursor:number
  scroll:number
  from:number
  to:number
  target:HTMLElement
  frame:number
  time:number
  active:boolean
  tabs:HTMLElement[]
  slots:number[]
  stride:number
}

function reset(drag:Drag) {
  cancelAnimationFrame(drag.frame)
  if(drag.target.hasPointerCapture(drag.pointer))drag.target.releasePointerCapture(drag.pointer)
  for(const tab of drag.tabs) {
    delete tab.dataset.moving
    tab.style.removeProperty('transform')
  }
}

function paint(drag:Drag,strip:HTMLElement,now:number) {
  const rect=strip.getBoundingClientRect()
  const zone=Math.min(rect.width/4,36)
  const speed=Math.max(-1,Math.min(1,drag.cursor<rect.left+zone
    ?(drag.cursor-rect.left-zone)/zone:Math.max(0,(drag.cursor-rect.right+zone)/zone)))
  if(speed)strip.scrollLeft+=speed*Math.min(32,now-drag.time)*.68
  drag.time=now

  const {from,slots,tabs,stride}=drag
  const dx=drag.cursor-drag.anchor+strip.scrollLeft-drag.scroll
  const position=slots[from]+dx
  // Slots are the potential left edges of this tab after insertion. Moving
  // the neighbours never changes the hit test, even when widths differ.
  const to=slots.reduce((best,left,i)=>Math.abs(position-left)<Math.abs(position-slots[best])?i:best,from)
  if(to!==drag.to) {
    drag.to=to
    for(let i=0;i<tabs.length;i++) {
      if(i===from)continue
      const shift=i>from&&i<=to?-stride:i<from&&i>=to?stride:0
      tabs[i].style.transform=shift?'translateX('+shift+'px)':''
    }
  }
  const left=Math.min(slots.at(-1)!,Math.max(slots[0],position))
  tabs[from].style.transform='translateX('+(left-slots[from])+'px)'
  return speed<0?strip.scrollLeft>0:speed>0&&strip.scrollLeft+strip.clientWidth<strip.scrollWidth-1
}

export function PageTabs({label,tabs,active,select,close,reorder,add,menu,className='',addLabel='新建标签页',closeMany,reopen}:PageTabsProps) {
  const strip=useRef<HTMLDivElement>(null)
  const [overflow,setOverflow]=useState(false)
  const drag=useRef<Drag|undefined>(undefined)
  const blockClick=useRef(false)
  const before=useRef<Map<HTMLElement,number>|undefined>(undefined)
  const ids=tabs.map(t=>t.id)
  const current=Math.max(0,ids.indexOf(active))
  const identity=JSON.stringify(ids)
  const indexForFocus=useRef<number|undefined>(undefined)

  function reveal(i:number) {
    const container=strip.current
    const item=container?.children[i] as HTMLElement|undefined
    if(!container||!item)return
    const left=item.offsetLeft, right=left+item.offsetWidth
    if(left<container.scrollLeft)container.scrollLeft=left
    else if(right>container.scrollLeft+container.clientWidth)container.scrollLeft=right-container.clientWidth
  }

  function cancel() {
    const state=drag.current
    if(!state)return
    drag.current=undefined
    reset(state)
  }
  function capture() {
    if(strip.current&&!reduced())before.current=new Map(Array.from(strip.current.children,child=>
      [child as HTMLElement,child.getBoundingClientRect().left]))
  }
  function move(from:number,to:number) {
    if(from===to||to<0||to>=ids.length)return
    capture()
    reorder(moved(ids,from,to))
  }
  function press(e:PointerEvent<HTMLButtonElement>,index:number) {
    if(e.button!==0||!e.isPrimary||!strip.current)return
    blockClick.current=false
    if(tabs.length<=1)return
    const stripEl=strip.current
    const elements=Array.from(stripEl.children) as HTMLElement[]
    const width=elements[index].offsetWidth
    drag.current={
      pointer:e.pointerId,anchor:e.clientX,cursor:e.clientX,scroll:stripEl.scrollLeft,from:index,to:index,
      target:e.currentTarget,frame:0,time:performance.now(),active:false,tabs:elements,
      slots:elements.map((t,i)=>t.offsetLeft+(i>index?t.offsetWidth-width:0)),
      stride:width+parseFloat(getComputedStyle(stripEl).columnGap),
    }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  function track(e:PointerEvent) {
    const state=drag.current
    if(!state||state.pointer!==e.pointerId)return
    state.cursor=e.clientX
    if(!state.active) {
      if(Math.abs(state.cursor-state.anchor)<5)return
      state.active=true
      blockClick.current=true
      state.tabs[state.from].dataset.moving='true'
    }
    const step=(now:number)=>{
      state.frame=0
      if(!strip.current||drag.current!==state)return
      if(paint(state,strip.current,now))state.frame=requestAnimationFrame(step)
    }
    if(!state.frame)state.frame=requestAnimationFrame(step)
  }
  function drop(e:PointerEvent) {
    const state=drag.current
    if(state?.pointer!==e.pointerId)return
    if(state.active&&strip.current) {
      state.cursor=e.clientX
      paint(state,strip.current,performance.now())
      move(state.from,state.to)
    }
    cancel()
  }
  useLayoutEffect(()=>{
    const el=strip.current!
    const pending=before.current
    before.current=undefined
    if(pending&&!reduced()) {
      for(const [item,x] of pending) {
        if(!item.isConnected||!item.animate)continue
        const offset=x-item.offsetLeft+el.scrollLeft-el.getBoundingClientRect().left
        if(Math.abs(offset)<1)continue
        item.getAnimations().forEach(animation=>animation.cancel())
        item.animate([{transform:'translateX('+offset+'px)'},{transform:'translateX(0)'}],
          {duration:175,easing:'cubic-bezier(.2,.7,.3,1)'})
      }
    }
    const focus=indexForFocus.current
    if(focus!=null) {
      indexForFocus.current=undefined
      el.children[Math.min(focus,ids.length-1)]?.querySelector<HTMLElement>('[role=tab]')?.focus({preventScroll:true})
    }
    reveal(current)
    return cancel
  },[active,identity])

  useLayoutEffect(()=>{
    const el=strip.current!
    const shade=()=>{
      if(!el.clientWidth)return
      el.toggleAttribute('data-fade-left',el.scrollLeft>1)
      el.toggleAttribute('data-fade-right',el.scrollLeft+el.clientWidth<el.scrollWidth-1)
    }
    const resize=new ResizeObserver(()=>{
      if(!drag.current)reveal(current)
      if(!el.clientWidth)return
      shade()
      const menu=el.parentElement?.querySelector<HTMLElement>('.page-tab-list')
      const width=el.clientWidth+(menu?menu.offsetWidth+4:0)
      setOverflow(el.scrollWidth>width+1)
    })
    resize.observe(el)
    for(const item of el.children)resize.observe(item)
    const wheel=(e:WheelEvent)=>{
      if(e.ctrlKey||e.metaKey||Math.abs(e.deltaX)>=Math.abs(e.deltaY)||el.scrollWidth<=el.clientWidth)return
      e.preventDefault()
      el.scrollLeft+=e.deltaY*(e.deltaMode===1?16:1)
    }
    const escape=(e:globalThis.KeyboardEvent)=>{
      if(e.key!=='Escape'||!drag.current?.active)return
      e.preventDefault()
      e.stopImmediatePropagation()
      cancel()
    }
    el.addEventListener('wheel',wheel,{passive:false})
    el.addEventListener('scroll',shade,{passive:true})
    window.addEventListener('keydown',escape,true)
    window.addEventListener('blur',cancel)
    return ()=>{
      resize.disconnect()
      el.removeEventListener('wheel',wheel)
      el.removeEventListener('scroll',shade)
      window.removeEventListener('keydown',escape,true)
      window.removeEventListener('blur',cancel)
    }
  },[current,identity])

  function remove(index:number) {
    if(tabs[index].pinned)return
    if(strip.current?.children[index]?.contains(document.activeElement))indexForFocus.current=index
    close(ids[index])
  }
  function context(event:MouseEvent,index:number) {
    const others=tabs.filter((tab,i)=>!tab.pinned&&i!==index).map(t=>t.id)
    const right=tabs.slice(index+1).filter(tab=>!tab.pinned).map(t=>t.id)
    const batch=(removed:string[])=>closeMany?closeMany(removed):removed.forEach(close)
    const extra=menu?.(ids[index])??[]
    menuFor(event,[
      ...extra,
      {label:'向左移动',icon:ArrowLeft,separator:extra.length>0,disabled:index===0,action:()=>move(index,index-1)},
      {label:'向右移动',icon:ArrowRight,disabled:index===ids.length-1,action:()=>move(index,index+1)},
      {label:'关闭标签页',icon:X,separator:true,disabled:tabs[index].pinned,action:()=>remove(index)},
      {label:'关闭其他标签页',icon:Columns2,disabled:!others.length,action:()=>batch(others)},
      {label:'关闭右侧标签页',icon:PanelRightClose,disabled:!right.length,action:()=>batch(right)},
      ...reopen&&!extra.some(item=>item.label.includes('重新打开'))?
        [{label:'重新打开关闭的标签页',icon:RotateCcw,action:reopen}]:[],
    ])
  }

  function show(i:number) {
    const button=strip.current?.children[i]?.querySelector<HTMLButtonElement>('[role=tab]')
    button?.focus({preventScroll:true})
    reveal(i)
    select(ids[i])
  }
  function key(e:KeyboardEvent,index:number) {
    if(e.key==='Delete'&&!tabs[index].pinned) {
      e.preventDefault()
      remove(index)
      return
    }
    const step=e.key==='ArrowLeft'?-1:e.key==='ArrowRight'?1:0
    if(!step&&e.key!=='Home'&&e.key!=='End')return
    e.preventDefault()
    e.stopPropagation()
    if(e.shiftKey&&step) {
      if(tabs[index+step])indexForFocus.current=index+step
      move(index,index+step)
      return
    }
    show(step?(index+step+ids.length)%ids.length:e.key==='Home'?0:ids.length-1)
  }

  return <div className={'page-tabs '+className} role="tablist" aria-label={label}>
    <div className="page-tab-strip" ref={strip}>
      {tabs.map(({id,title,icon:Icon,hint,pinned},i)=><div className="page-tab" key={id} data-tab-id={id}
        data-active={i===current} role="presentation" onContextMenu={e=>context(e,i)}
        onMouseDown={e=>{if(e.button===1)e.preventDefault()}}
        onAuxClick={e=>{if(e.button===1){e.preventDefault();remove(i)}}}>
        <button type="button" role="tab" aria-selected={i===current} title={hint||title} aria-label={title}
          tabIndex={i===current?0:-1} onClick={e=>{if(!blockClick.current||e.detail===0)select(id)}} onKeyDown={event=>key(event,i)}
          onPointerDown={e=>press(e,i)} onPointerMove={track} onPointerUp={drop}
          onLostPointerCapture={cancel} onPointerCancel={cancel}>
          {Icon&&<Icon size={15}/>}<span className="truncate">{title}</span>
        </button>
        {pinned?<Pin className="page-tab-pin" size={13}/>:<button type="button" tabIndex={-1} className="page-tab-close"
          aria-label={'关闭标签页 '+title} title="关闭标签页" onClick={()=>remove(i)}><X size={13}/></button>}
      </div>)}
    </div>
    {overflow&&<Menu label={label+'列表'} className="page-tab-list"
      choices={tabs.map((tab,i)=>({key:tab.id,label:tab.title,icon:tab.icon,selected:i===current,action:()=>show(i)}))}>
      <ChevronDown size={15}/>
    </Menu>}
    {add&&<button type="button" className="page-tab-add" aria-label={addLabel} title={addLabel} onClick={add}><Plus size={16}/></button>}
  </div>
}
