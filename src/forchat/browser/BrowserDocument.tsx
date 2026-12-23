import {useCallback,useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import {ArrowLeft,ArrowRight,Globe2,House,X} from 'lucide-react'
import {IconButton} from '../../shared/ui'
import {ElementPicker,pickHint} from '../../files/ElementPicker'
import {checkedDetails,type ElementReference} from '../../files/elementProbe'
import {errorText} from '../api'
import './browser.css'

type Status={url:string;title:string;loading:boolean;canBack:boolean;canForward:boolean;picking:boolean;error:string}
type Update={id:string}&(Status&{type:'state'}|{type:'element';url:string;element:unknown}|{type:'cover';image:string|null})
type Command={action:'open';url:string;preview?:boolean}|{action:'bounds';cover?:boolean;rect?:{x:number;y:number;width:number;height:number}}|
  {action:'stop'|'pick'|'cancel'|'back'|'forward'|'close'}
export type BrowserAPI={
  command:(id:string,op:Command)=>Promise<void>
  subscribe:(handler:(event:Update)=>void)=>()=>void
}
type Props={
  url:string;active:boolean;frame:boolean;title:string;source?:string
  cite:(element:ElementReference)=>void;tools?:ReactNode;home?:()=>void
}
const initial:Status={url:'',title:'',loading:true,canBack:false,canForward:false,picking:false,error:''}

export function httpAddress(text:string){
  const value=text.trim()
  if(!value||value.length>8192||/[\u0000-\u001f]/.test(value))throw Error('请填写网页地址。')
  if(/^[a-z][a-z\d.+-]*:/i.test(value)&&!/^https?:\/\//i.test(value)&&!/^[\w.-]+:\d+([/?#]|$)/.test(value))
    throw Error('仅支持 HTTP 或 HTTPS 地址。')
  const url=new URL(/^https?:\/\//i.test(value)?value:
    (/^(localhost|127\.[\d.]+|10\.[\d.]+|192\.168\.[\d.]+|172\.(?:1[6-9]|2\d|3[01])\.[\d.]+|\[::1\])(:|\/|$)/i.test(value)?'http://':'https://')+value)
  if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.origin===location.origin||
      url.port&&url.port===location.port&&['localhost','127.0.0.1','[::1]'].includes(url.hostname))throw Error('此地址不可用于网页浏览。')
  return url.href
}

function referenceAddress(raw:string){
  const url=new URL(raw)
  const path=url.pathname.split('/').map(s=>s.length>48||/[a-f0-9]{24}/i.test(s)?'…':s).join('/')
  return (url.origin+path).slice(0,520)
}

function Address({url,open,loading,stop}:{url:string;open:(url:string)=>void;loading?:boolean;stop?:()=>void}){
  const [editing,edit]=useState<string>()
  const [problem,fail]=useState('')
  useEffect(()=>{edit(undefined);fail('')},[url])
  return <form className="fc-browser-address" onSubmit={e=>{
    e.preventDefault()
    try{const next=httpAddress(editing??url);open(next);edit(undefined);fail('')}
    catch{fail('请输入有效的 HTTP 或 HTTPS 网页地址。')}
  }}>
    <Globe2 size={15}/>
    <input aria-label="浏览地址" type="text" autoComplete="off" spellCheck={false}
      value={editing??url} placeholder="输入网址" onFocus={e=>e.target.select()}
      onChange={e=>{edit(e.target.value);fail('')}}
      onKeyDown={e=>{if(e.key==='Escape'){edit(undefined);fail('');e.currentTarget.blur()}}}/>
    {loading&&stop?<IconButton type="button" label="停止加载" icon={X} size={14} onClick={stop}/>:
      <IconButton type="submit" label="打开网页" icon={ArrowRight} size={15}/>}
    {problem&&<span role="alert">{problem}</span>}
  </form>
}

export function BrowserBar({url='',open,home,state,stop,go,picker,tools,title}:{
  url?:string;open?:(url:string)=>void;home?:()=>void;state?:Status;stop?:()=>void
  go?:(action:'back'|'forward')=>void;picker?:{picking:boolean;available:boolean;choose:()=>void}
  tools?:ReactNode;title?:{text:string;source?:string}
}){
  return <div className="fd-toolbar fc-browser-toolbar">
    {(home||!state)&&<IconButton label="浏览器起始页" icon={House} disabled={!home} onClick={home}/>}
    {open?<><IconButton label="网页后退" icon={ArrowLeft} disabled={!state?.canBack} onClick={()=>go?.('back')}/>
      <IconButton label="网页前进" icon={ArrowRight} disabled={!state?.canForward} onClick={()=>go?.('forward')}/>
      <Address url={state?.url||url} loading={state?.loading} stop={stop} open={open}/></>:
      <span className="truncate fc-preview-source" title={title?.source}>{title?.text}</span>}
    <ElementPicker picking={!!picker?.picking} disabled={!picker?.available&&!picker?.picking} choose={()=>picker?.choose()}/>
    {tools}
  </div>
}

export function BrowserDocument({url,active,frame,title,source,cite,tools,home}:Props){
  const api=frame?undefined:window.forchat?.browser
  const [id]=useState(()=>crypto.randomUUID())
  const [state,update]=useState(initial)
  const [cover,backdrop]=useState<string|null>(null)
  const [error,fail]=useState('')
  const [available,allow]=useState(false)
  const [picking,mark]=useState(false)
  const pending=useRef(false)
  const activeNow=useRef(active)
  const latest=useRef(cite)
  activeNow.current=active
  latest.current=cite
  const stage=useRef<HTMLDivElement>(null)
  const iframe=useRef<HTMLIFrameElement>(null)
  const link=useRef<MessagePort|null>(null)
  const dispatch=useCallback((op:Command)=>{
    if(!api)return
    void api.command(id,op).catch(e=>{pending.current=false;mark(false);fail(errorText(e))})
  },[api,id])
  const selected=useCallback((value:unknown,address?:string)=>{
    if(!pending.current||!activeNow.current)return
    pending.current=false
    mark(false)
    if(!value)return
    const details=checkedDetails(value)
    if(!details)return fail('页面元素已变化，请重新选取。')
    const origin=source??referenceAddress(address??url)
    latest.current({...details,source:origin})
  },[source,url])
  const stop=useCallback(()=>{
    pending.current=false
    mark(false)
    if(frame)link.current?.postMessage('cancel')
    else dispatch({action:'cancel'})
  },[frame,dispatch])
  const begin=useCallback(()=>{
    if(!activeNow.current||!available)return
    fail('')
    pending.current=true
    mark(true)
    if(frame){
      iframe.current?.focus({preventScroll:true})
      link.current?.postMessage('pick')
    }else dispatch({action:'pick'})
  },[available,frame,dispatch])

  function loaded(){
    const win=iframe.current?.contentWindow
    if(!win)return
    link.current?.close()
    pending.current=false
    mark(false);allow(false);fail('')
    const {port1,port2}=new MessageChannel()
    link.current=port1
    port1.onmessage=e=>{
      if(link.current!==port1)return
      if(e.data?.type==='ready')allow(true)
      if(e.data?.type==='done')selected(e.data.element)
    }
    // The sandbox has an opaque origin. Transfer a fresh, private reply port
    // only to this frame, with no user, session or service data in the message.
    win.postMessage('forchat:inspect','*',[port2])
  }

  useLayoutEffect(()=>{
    if(frame)return ()=>{link.current?.close();link.current=null}
    if(!api)return
    const unsubscribe=api.subscribe(event=>{
      if(event.id!==id)return
      if(event.type==='element')return selected(event.element,event.url)
      if(event.type==='cover')return backdrop(activeNow.current?event.image:null)
      update(event)
      allow(!!event.url&&!event.loading&&!event.error)
      if(!event.picking&&pending.current){pending.current=false;mark(false)}
    })
    dispatch({action:'open',url,preview:!!source})
    return ()=>{unsubscribe();dispatch({action:'close'})}
  },[api,id,frame,url,dispatch,selected,source])

  useLayoutEffect(()=>{
    if(!active){stop();return}
    function key(e:KeyboardEvent){
      if(e.key==='Escape'&&pending.current){e.preventDefault();e.stopImmediatePropagation();stop()}
    }
    window.addEventListener('keydown',key,true)
    window.addEventListener('workbench-select-element',begin)
    return ()=>{
      window.removeEventListener('keydown',key,true)
      window.removeEventListener('workbench-select-element',begin)
    }
  },[active,begin,stop])

  // A native WebContentsView sits above the DOM. Hide it for menus and dialogs
  // and keep its physical bounds inside the active pane when resizing or zooming.
  useLayoutEffect(()=>{
    const host=stage.current
    if(!api||!host||!active)return
    let task=0,last=''
    function align(){
      task=0
      const r=host!.getBoundingClientRect()
      const obscured=!!host!.closest('.fc-project-desk[data-talking=true][data-expanded=true]')||
        !!document.querySelector('dialog[open],.popup,.context-menu')
      const rect=!document.hidden&&r.width>1&&r.height>1?{x:r.x,y:r.y,width:r.width,height:r.height}:undefined
      const key=JSON.stringify([rect,obscured,devicePixelRatio])
      if(key!==last){last=key;dispatch({action:'bounds',rect,cover:obscured})}
    }
    function queue(){if(!task)task=requestAnimationFrame(align)}
    const size=new ResizeObserver(queue)
    size.observe(host)
    const dom=new MutationObserver(queue)
    dom.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['open','data-mobile-menu','data-expanded','hidden','data-talking']})
    window.addEventListener('resize',queue)
    document.addEventListener('visibilitychange',queue)
    document.addEventListener('scroll',queue,true)
    align()
    return ()=>{
      cancelAnimationFrame(task);size.disconnect();dom.disconnect()
      window.removeEventListener('resize',queue)
      document.removeEventListener('visibilitychange',queue)
      document.removeEventListener('scroll',queue,true)
      backdrop(null)
      dispatch({action:'bounds'})
    }
  },[active,api,dispatch])
  return <div className="fc-browser-document" data-picking={picking} data-native={!!api}>
    <BrowserBar state={state} home={home} url={url} title={{text:title,source}} tools={tools}
      go={action=>dispatch({action})} stop={()=>dispatch({action:'stop'})}
      open={!source&&api?next=>{stop();fail('');dispatch({action:'open',url:next})}:undefined}
      picker={{picking,available,choose:picking?stop:begin}}/>
    {picking&&<div className="fc-pick-tip" role="status">{pickHint}</div>}
    {(error||state.error)&&<p className="fd-hint" role="alert">{error||state.error}</p>}
    <div className="fc-browser-stage" ref={stage}>
      {cover&&<img className="fc-browser-cover" alt="" src={cover} draggable={false}/>}
      {frame?<iframe ref={iframe} title={title} sandbox="allow-scripts" referrerPolicy="no-referrer"
        onLoad={loaded} src={url}/>:!api&&<p className="fd-hint" role="status">请在 ForChat 桌面端打开此网页。</p>}
    </div>
  </div>
}
