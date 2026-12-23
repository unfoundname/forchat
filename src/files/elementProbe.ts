// This module also runs in the isolated preview document. Keep it self-contained.
export interface ElementDetails {
  tag:string;label:string;selector:string
  x:number;y:number;width:number;height:number
  viewportWidth:number;viewportHeight:number
  style:string
}
export type ElementReference=ElementDetails & {source:string}
const controls='button,a,input,textarea,select,summary,[role="button"],[role="tab"],[role="link"],[role="switch"],[role="checkbox"]'
const privateFields='input,textarea,select,option,[contenteditable]:not([contenteditable="false"]),[role="textbox"],[data-private]'
const skip=privateFields+',script,style,template,noscript,[hidden],[aria-hidden="true"]'
const tidy=(value:string|null,length:number)=>Array.from((value??'').replace(/[\p{C}\s]+/gu,' ').trim()).slice(0,length).join('').slice(0,length).replace(/[\ud800-\udbff]$/,'')
const token=(value:string)=>/^[a-zA-Z_][a-zA-Z0-9_-]{0,45}$/.test(value)&&!/[a-fA-F\d]{16}/.test(value)
const tagOf=(el:Element)=>/^[a-zA-Z][\w-]{0,47}$/.test(el.localName)?el.localName:'*'

export function elementAt(doc:Document,x:number,y:number){
  let el=doc.elementFromPoint(x,y)
  if(!el||el===doc.documentElement)return
  for(let n=0;n<8&&el.shadowRoot;n++){
    const child=el.shadowRoot.elementFromPoint(x,y)
    if(!child||child===el)break
    el=child
  }
  return el.closest(controls)??el.closest('svg')??el
}

function elementText(el:Element){
  if(el.closest('[data-private],input[type=password]'))return ''
  const hint=el.getAttribute('aria-label')||el.getAttribute('alt')||el.getAttribute('placeholder')
  if(hint)return tidy(hint,120)
  if(el.closest(skip))return ''
  const doc=el.ownerDocument
  const range=doc.createRange()
  const tree=doc.createTreeWalker(el,NodeFilter.SHOW_TEXT)
  let text=''
  for(let i=0;i<120&&text.length<180;i++){
    const node=tree.nextNode()
    if(!node)break
    const parent=node.parentElement
    if(!parent||parent.closest(skip)||!node.textContent?.trim())continue
    range.selectNodeContents(node)
    if(!range.getClientRects().length||doc.defaultView?.getComputedStyle(parent).visibility==='hidden')continue
    text+=' '+node.textContent.slice(0,160)
  }
  return tidy(text,120)
}

function selectorFor(el:Element){
  const parts:string[]=[]
  let node:Element|null=el
  let length=0
  for(let i=0;node&&i<28;i++){
    const name=tagOf(node)
    const root=node.getRootNode() as Document|ShadowRoot
    let part=name
    if(token(node.id)&&root.querySelectorAll('#'+node.id).length===1){
      parts.unshift(name+'#'+node.id)
      node='host' in root?root.host:null
      if(node)parts.unshift('>>>')
      continue
    }
    const test=node.getAttribute('data-testid')??''
    if(token(test))part+='[data-testid="'+test+'"]'
    else part+=Array.from(node.classList).filter(token).slice(0,2).map(v=>'.'+v).join('')
    const parent:Element|null=node.parentElement
    if(parent||'host' in root){
      const siblings=Array.from((parent??root).children).filter(s=>s.localName===node?.localName)
      if(siblings.length>1)part+=':nth-of-type('+(siblings.indexOf(node)+1)+')'
    }
    length+=part.length+3
    if(length>880)break
    parts.unshift(part)
    if(!parent&&'host' in root){parts.unshift('>>>');node=root.host}
    else node=parent
    if(node?.localName==='html')break
  }
  return parts.join(' > ').replaceAll(' > >>> > ',' >>> ').replace(/^>>> > /,'').slice(0,1024)
}

export function elementDetails(el:Element):ElementDetails{
  const rect=el.getBoundingClientRect()
  const doc=el.ownerDocument
  const win=doc.defaultView!
  const computed=win.getComputedStyle(el)
  const style=['font-size','line-height','color','background-color','padding','border-radius']
    .map(key=>[key,computed.getPropertyValue(key)])
    .filter(([,v])=>!!v&&v!=='0px'&&v!=='normal'&&v!=='rgba(0, 0, 0, 0)'&&/^[\w%(),. /-]{1,72}$/.test(v))
    .map(([key,value])=>key+': '+value).join('; ')
  return {tag:tagOf(el),label:elementText(el),selector:selectorFor(el),
    x:Math.round(rect.left),y:Math.round(rect.top),width:Math.round(rect.width),height:Math.round(rect.height),
    viewportWidth:win.innerWidth,viewportHeight:win.innerHeight,style}
}

// Do not trust a guest to supply URLs, project identity or executable markup.
export function checkedDetails(raw:unknown):ElementDetails|undefined{
  if(!raw||typeof raw!=='object')return
  const data=raw as ElementDetails
  const {tag,label,selector,x,y,width,height,viewportWidth,viewportHeight,style}=data
  if(typeof tag!=='string'||!/^([a-zA-Z][\w-]{0,47}|\*)$/.test(tag)||
    typeof label!=='string'||label.length>120||typeof selector!=='string'||!selector||selector.length>1024||
    typeof style!=='string'||style.length>620||
    ![x,y,width,height,viewportWidth,viewportHeight].every(v=>Number.isSafeInteger(v)&&Math.abs(v)<1e7)||
    Math.min(width,height)<0||Math.min(viewportWidth,viewportHeight)<1)return
  return {tag,label:tidy(label,120),selector:tidy(selector,1024),style:tidy(style,620),
    x,y,width,height,viewportWidth,viewportHeight}
}

type Finish=(result:ElementDetails|null,element?:Element)=>void
export function inspectDocument(doc:Document,finish:Finish,surface?:HTMLElement){
  const win=doc.defaultView!
  const painter=surface?.ownerDocument??doc
  const container=painter.createElement('div')
  container.setAttribute('data-forchat-inspector','')
  container.setAttribute('aria-hidden','true')
  container.style.cssText='all:initial!important;display:block!important;position:fixed!important;inset:0!important;pointer-events:none!important;z-index:2147483647!important;overflow:hidden!important;'
  if(surface)container.style.setProperty('position','absolute','important')
  const shadow=surface?container:container.attachShadow({mode:'closed'})
  const box=painter.createElement('div'), badge=painter.createElement('div')
  if(surface){box.className='html-target';badge.className='html-inspector-label'}
  box.style.cssText='position:absolute;box-sizing:border-box;outline:2px solid #3485ff;outline-offset:-1px;background:#3485ff1f;border-radius:3px;pointer-events:none'
  badge.style.cssText='position:absolute;max-width:calc(100% - 12px);box-sizing:border-box;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;background:#172238;color:white;box-shadow:0 3px 12px #0003;border-radius:6px;font:500 12px/18px system-ui,sans-serif;padding:4px 9px;pointer-events:none;direction:ltr'
  box.hidden=badge.hidden=true
  shadow.append(box,badge)
  const root=surface??doc.documentElement
  root.append(container)
  const cue=doc.createElement('style')
  cue.textContent='html *,html {cursor:crosshair !important;user-select:none !important}'
  doc.documentElement.append(cue)
  const cleanup=new AbortController()
  const opts={capture:true,signal:cleanup.signal,passive:false}
  let frame=0
  let point:{x:number;y:number}|undefined
  let current:Element|undefined
  let depth=0
  const stop=(e:Event)=>{e.preventDefault();e.stopImmediatePropagation()}
  function close(value:ElementDetails|null){
    if(cleanup.signal.aborted)return
    cleanup.abort()
    if(frame)win.cancelAnimationFrame(frame)
    container.remove()
    cue.remove()
    finish(value,value?current:undefined)
  }
  function measure(){
    frame=0
    let el=point?elementAt(doc,point.x,point.y):doc.activeElement??undefined
    for(let i=0;i<depth&&el?.parentElement&&el!==doc.body;i++)el=el.parentElement
    current=el
    if(!el){box.hidden=badge.hidden=true;return}
    const b=el.getBoundingClientRect()
    const w=win.innerWidth,h=win.innerHeight
    const left=Math.max(0,b.left), top=Math.max(0,b.top)
    const right=Math.min(w,b.right),bottom=Math.min(h,b.bottom)
    if(right<=left||bottom<=top){box.hidden=badge.hidden=true;current=undefined;return}
    box.hidden=badge.hidden=false
    Object.assign(box.style,{left:left+'px',top:top+'px',width:(right-left)+'px',height:(bottom-top)+'px'})
    const id=token(el.id)?'#'+el.id:''
    badge.textContent=tagOf(el)+id+'   ·   '+Math.round(b.width)+' × '+Math.round(b.height)+' px'
    badge.style.left=Math.max(5,Math.min(left,w-badge.offsetWidth-6))+'px'
    const above=top-badge.offsetHeight-6
    badge.style.top=Math.max(4,above>=4?above:Math.min(bottom+6,h-badge.offsetHeight-5))+'px'
  }
  function update(){if(!frame)frame=win.requestAnimationFrame(measure)}
  function move(e:MouseEvent){
    if(!point||point.x!==e.clientX||point.y!==e.clientY)depth=0
    point={x:e.clientX,y:e.clientY}
    update()
  }
  function pick(){
    if(frame)win.cancelAnimationFrame(frame)
    measure()
    if(current)close(elementDetails(current))
  }
  for(const type of ['pointerdown','mousedown','mouseup','auxclick','dblclick','dragstart','submit','beforeinput','contextmenu']){
    win.addEventListener(type,stop,opts)
  }
  win.addEventListener('pointerup',e=>{
    stop(e)
    // Disabled controls have no click event in Chromium.
    if(e.isTrusted&&e.button===0&&elementAt(doc,e.clientX,e.clientY)?.matches(':disabled')){
      point={x:e.clientX,y:e.clientY}
      pick()
    }
  },opts)
  win.addEventListener('pointermove',move,opts)
  win.addEventListener('click',e=>{
    stop(e)
    if(e.isTrusted&&e.button===0){point={x:e.clientX,y:e.clientY};pick()}
  },opts)
  win.addEventListener('keydown',e=>{
    if(e.key==='Escape'){stop(e);close(null)}
    else if(e.key==='Enter'&&e.isTrusted){stop(e);pick()}
    else if(e.key==='ArrowUp'||e.key==='ArrowDown'){
      stop(e)
      if(e.key==='ArrowUp'&&current&&current!==doc.body)depth++
      if(e.key==='ArrowDown'&&depth>0)depth--
      update()
    }else if(!['Shift','Control','Alt','Meta','PageUp','PageDown','Home','End'].includes(e.key))stop(e)
  },opts)
  doc.addEventListener('mouseleave',()=>{point=undefined;current=undefined;box.hidden=badge.hidden=true},opts)
  win.addEventListener('scroll',update,opts)
  win.addEventListener('resize',update,opts)
  win.addEventListener('pagehide',()=>close(null),opts)
  return ()=>close(null)
}

export function connectPreview(){
  if(window.parent===window)return
  let cancel:(()=>void)|undefined
  let port:MessagePort|undefined
  window.addEventListener('message',e=>{
    if(e.source!==window.parent||e.data!=='forchat:inspect' || !e.ports[0])return
    e.stopImmediatePropagation()
    cancel?.()
    port?.close()
    const connection=e.ports[0]
    port=connection
    connection.onmessage=({data})=>{
      if(data==='cancel'){cancel?.();return}
      if(data!=='pick')return
      cancel?.()
      cancel=inspectDocument(document,element=>{
        cancel=undefined
        connection.postMessage({type:'done',element})
      })
      window.focus()
      connection.postMessage({type:'picking'})
    }
    connection.postMessage({type:'ready'})
  },true)
}
