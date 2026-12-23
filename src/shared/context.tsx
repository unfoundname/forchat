import { useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import { createPortal, flushSync } from 'react-dom'
import { ClipboardPaste, Copy, Scissors, TextSelect, type LucideIcon } from 'lucide-react'
import './context.css'

export type ContextAction = {
  label:string
  action:()=>void
  icon?:LucideIcon
  disabled?:boolean
  separator?:boolean
  shortcut?:string
}
type Source=MouseEvent|ReactMouseEvent
interface Request {
  x:number
  y:number
  target:Element|null
  host:Element
  anchor:HTMLElement|null
  choices:readonly ContextAction[]
}
const show='workbench:contextmenu'
const notice='workbench:clipboard-notice'
const ignored=[
  '.search-dialog','.search-input','.search-results','.mod-search','.need-search','.batch-search','.git-search.searching',
  '[type=search]','[role=search]','[aria-label^="搜索"]','[data-no-context]','[role=menu]',
].join(',')

// The closest handler owns a right click. An empty list deliberately suppresses ancestor actions.
export function menuFor(event:Source,choices:readonly ContextAction[]) {
  event.preventDefault()
  event.stopPropagation()
  const target=event.target instanceof Element?event.target:null
  if(!choices.length||target?.closest(ignored)) {
    window.dispatchEvent(new CustomEvent(show))
    return
  }
  const anchor=target?.closest<HTMLElement>('button,input,textarea,a,[tabindex]')??null
  const keyboard=!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY)||(event.clientX===0&&event.clientY===0)
  const rect=keyboard?(anchor||target)?.getBoundingClientRect():undefined
  const detail:Request={
    x:rect?rect.left+12:event.clientX||0,y:rect?rect.bottom:event.clientY||0,
    host:target?.closest('dialog[open]')??document.body,anchor,choices,target,
  }
  window.dispatchEvent(new CustomEvent(show,{detail}))
}

function warn(message:string) {
  window.dispatchEvent(new CustomEvent(notice,{detail:message}))
}

export async function copyText(text:string) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    warn('未能复制，请检查剪贴板权限。')
    return false
  }
}

const shortcut=(letter:string)=>(/Mac|iPhone|iPad/.test(navigator.platform)?'Cmd + ':'Ctrl + ')+letter

function editChoices(input:HTMLInputElement|HTMLTextAreaElement):ContextAction[] {
  const {selectionStart:start,selectionEnd:end,value}=input
  if(input.disabled||start===null||end===null)return []
  const selected=value.slice(start,end)
  const privateText=input.type==='password'
  function change(text:string) {
    if(!input.isConnected||input.readOnly||input.disabled||input.value!==value)return
    input.focus({preventScroll:true})
    input.setSelectionRange(start,end)
    // Let the browser maintain the text field's undo stack when possible.
    if(document.execCommand(text?'insertText':'delete',false,text))return
    if(input.maxLength>=0)text=text.slice(0,Math.max(0,input.maxLength-value.length+selected.length))
    input.setRangeText(text,start!,end!,'end')
    input.dispatchEvent(new InputEvent('input',{bubbles:true,data:text,inputType:text?'insertText':'deleteContentBackward'}))
  }
  const items:ContextAction[]=[]
  if(!privateText) {
    if(!input.readOnly)items.push({label:'剪切',icon:Scissors,shortcut:shortcut('X'),disabled:!selected,
      action:async()=>{ if(await copyText(selected))change('') }})
    items.push({label:'复制',icon:Copy,shortcut:shortcut('C'),disabled:!selected,action:()=>copyText(selected)})
  }
  if(!input.readOnly)items.push({label:'粘贴',icon:ClipboardPaste,shortcut:shortcut('V'),action:async()=>{
    try {
      const text=await navigator.clipboard.readText()
      if(text)change(text)
    } catch { warn('无法读取剪贴板，请按 '+shortcut('V')+' 粘贴。') }
  }})
  if(value)items.push({label:'全选',icon:TextSelect,shortcut:shortcut('A'),separator:items.length>0,
    action:()=>{input.focus({preventScroll:true});input.select()}})
  return items
}

function fallback(event:MouseEvent) {
  const target=event.target
  if(!(target instanceof Element)||target.closest(ignored))return
  if(target instanceof HTMLInputElement||target instanceof HTMLTextAreaElement) {
    menuFor(event,editChoices(target))
    return
  }
  const selection=window.getSelection()
  const text=selection?.toString()
  if(text&&selection?.containsNode(target,true))
    menuFor(event,[{label:'复制',icon:Copy,shortcut:shortcut('C'),action:()=>copyText(text)}])
}

function Popup({request,close}:{request:Request;close:()=>void}) {
  const ref=useRef<HTMLDivElement>(null)
  const {choices,anchor,host}=request
  function dismiss() {
    close()
    if(anchor?.isConnected)anchor.focus({preventScroll:true})
  }
  useLayoutEffect(()=>{
    const panel=ref.current!
    const {offsetWidth:w,offsetHeight:h}=panel
    const edge=8
    const left=request.x+w+edge<=innerWidth ? request.x : request.x-w
    const top=request.y+h+edge<=innerHeight ? request.y : request.y-h
    panel.style.left=Math.max(edge,Math.min(innerWidth-edge-w,left))+'px'
    panel.style.top=Math.max(edge,Math.min(innerHeight-edge-h,top))+'px'
    panel.style.transformOrigin=(left<request.x?'right':'left')+' '+(top<request.y?'bottom':'top')
    panel.scrollTop=0
    const first=panel.querySelector<HTMLElement>('button:enabled')??panel
    first.focus({preventScroll:true})
    const outside=(event:Event)=>{
      if(!(event.target instanceof Node)||!panel.contains(event.target))close()
    }
    const onKey=(event:KeyboardEvent)=>{
      if(event.key==='Escape'||event.key==='Tab') {
        event.preventDefault()
        event.stopImmediatePropagation()
        dismiss()
      }
    }
    window.addEventListener('keydown',onKey,true)
    document.addEventListener('pointerdown',outside,true)
    document.addEventListener('focusin',outside,true)
    // A browser may deliver a previous scroll-into-view after the context
    // menu opens. Close on new movement, including before the next paint.
    const offsets=new Map<Element,[number,number]>()
    for(let el=request.target;el;el=el.parentElement)offsets.set(el,[el.scrollLeft,el.scrollTop])
    function scroll(e:Event) {
      const el=e.target
      if(el instanceof Element&&e.isTrusted) {
        const before=offsets.get(el)
        if(before&&before[0]===el.scrollLeft&&before[1]===el.scrollTop)return
      }
      outside(e)
    }
    window.addEventListener('scroll',scroll,true)
    window.addEventListener('resize',close)
    window.addEventListener('blur',close)
    host.addEventListener('close',close)
    return ()=>{
      window.removeEventListener('keydown',onKey,true)
      document.removeEventListener('pointerdown',outside,true)
      document.removeEventListener('focusin',outside,true)
      window.removeEventListener('scroll',scroll,true)
      window.removeEventListener('resize',close)
      window.removeEventListener('blur',close)
      host.removeEventListener('close',close)
    }
  },[request])
  return <div ref={ref} role="menu" aria-label="右键菜单" className="popup context-menu" tabIndex={-1}
    onKeyDown={event=>{
      const items=Array.from(ref.current!.querySelectorAll<HTMLButtonElement>('button:enabled'))
      if(!items.length)return
      if(event.ctrlKey||event.metaKey) {
        const found=choices.findIndex(item=>item.shortcut===shortcut(event.key.toUpperCase()))
        if(found>=0) {
          event.preventDefault()
          ref.current!.querySelectorAll<HTMLButtonElement>('button')[found]?.click()
        }
        return
      }
      const key=event.key
      if(!['ArrowDown','ArrowUp','Home','End'].includes(key))return
      event.preventDefault()
      event.stopPropagation()
      const active=items.findIndex(item=>item===document.activeElement)
      const next=key==='Home'?0:key==='End'?items.length-1:(active+items.length+(key==='ArrowDown'?1:-1))%items.length
      items[next].focus({preventScroll:true})
      items[next].scrollIntoView({block:'nearest'})
    }}>
    {choices.map(({icon:Icon,label,action,disabled,shortcut,separator},index)=>
      <button role="menuitem" type="button" aria-label={label} disabled={disabled} tabIndex={-1}
        data-separate={separator||undefined} key={index} onClick={()=>{dismiss();action()}}>
        {Icon&&<Icon size={16}/>}<span>{label}</span>{shortcut&&<kbd>{shortcut}</kbd>}
      </button>)}
  </div>
}

export function ContextMenus() {
  const [request,open]=useState<Request>()
  const [message,status]=useState('')
  useLayoutEffect(()=>{
    let timeout=0
    // A following Escape or arrow key must belong to the menu, not the editor below.
    const receive=(e:Event)=>flushSync(()=>open((e as CustomEvent<Request>).detail??undefined))
    const announce=(e:Event)=>{
      status((e as CustomEvent<string>).detail)
      window.clearTimeout(timeout)
      timeout=window.setTimeout(()=>status(''),2800)
    }
    // Capture prevents native menus even on blank surfaces and stopped events.
    // Business handlers run in between. Only unclaimed events get text actions.
    const prevent=(e:MouseEvent)=>{
      e.preventDefault()
      open(undefined)
      if(e.target instanceof Element&&e.target.closest(ignored))e.stopPropagation()
    }
    const keyboard=(e:KeyboardEvent)=>{
      if(e.key!=='ContextMenu'&&!(e.shiftKey&&e.key==='F10'))return
      if(!(e.target instanceof Element)||e.isComposing)return
      e.preventDefault()
      e.target.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:2}))
    }
    window.addEventListener(show,receive)
    window.addEventListener(notice,announce)
    document.addEventListener('contextmenu',prevent,true)
    document.addEventListener('contextmenu',fallback)
    document.addEventListener('keydown',keyboard,true)
    return ()=>{
      window.clearTimeout(timeout)
      window.removeEventListener(show,receive)
      window.removeEventListener(notice,announce)
      document.removeEventListener('contextmenu',prevent,true)
      document.removeEventListener('contextmenu',fallback)
      document.removeEventListener('keydown',keyboard,true)
    }
  },[])
  return <>
    {request&&createPortal(<Popup request={request} close={()=>open(undefined)}/>,request.host)}
    {message&&createPortal(<div role="status" className="clipboard-notice">{message}</div>,
      document.querySelector('dialog[open]')??document.body)}
  </>
}
