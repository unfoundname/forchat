import {elementAt,elementDetails,inspectDocument} from './elementProbe'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { CodeXml, Copy, Quote, SquareDashedMousePointer, TextSelect } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { markRange, selectionIn, sourceRange, type FileQuote, type FileReveal } from './fileAnchors'

// This is the only document ever navigated to. User markup never reaches srcdoc,
// a live document parser, or an executable browsing context.
const shell = `<!doctype html><html lang="zh-CN"><head>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-src 'none'; object-src 'none'; script-src 'none'; connect-src 'none'">
<meta name="referrer" content="no-referrer">
<style>body{font-family:system-ui,sans-serif;overflow-wrap:anywhere}img{max-width:100%}
::highlight(file-source){background:#d9d9d9;color:#171717}</style></head><body></body></html>`

const allowed = new Set(('main header footer nav aside section article address div p span a h1 h2 h3 h4 h5 h6 '+
  'ol ul li dl dt dd menu details summary pre code samp blockquote q time kbd mark del ins strong em small '+
  'b i u s sub sup br hr wbr bdi bdo abbr cite figure figcaption picture img fieldset legend label button '+
  'input textarea datalist select optgroup option output meter progress form table thead tbody tfoot tr th td colgroup col caption').split(' '))
const attributes = new Set(('id class title role lang dir aria-label aria-hidden aria-current aria-pressed aria-selected '+
  'alt width height open placeholder value disabled checked selected multiple rows cols colspan rowspan min max step').split(' '))
// Static charts only. Never copy use/image, links, scripts, foreignObject, animation or event handlers.
const shapes=new Set(('svg g title desc defs path rect line circle ellipse polyline polygon '+
  'text tspan linearGradient radialGradient stop').split(' '))
const geometry=new Set(('id class role aria-label aria-hidden width height x y x1 y1 x2 y2 cx cy r rx ry d points '+
  'transform viewBox preserveAspectRatio fill fill-opacity fill-rule opacity stroke stroke-width stroke-dasharray '+
  'stroke-linecap stroke-linejoin stroke-opacity offset stop-color stop-opacity gradientUnits gradientTransform '+
  'text-anchor font-size').split(' '))
const inlineImage = /^data:image\/(?:png|gif|jpeg|webp|avif);base64,[a-z\d+/=\s]+$/i
const resource = /url\s*\(|(?:image|image-set|cross-fade|src|paint|element|expression)\s*\(|@import|\\/i

// Parse CSS without attaching it. Keep individual declarations; no imports,
// font-face rules or URL-valued properties. CSP is the independent network guard.
function clean(style:CSSStyleDeclaration) {
  const properties:string[]=[]
  // Chromium leaves longhands empty until a shorthand containing var() resolves.
  const background=style.getPropertyValue('background')
  if(background.includes('var(')&&!resource.test(background)){
    properties.push('background:'+background+(style.getPropertyPriority('background')?' !important':''))
  }
  for (let i=0;i<style.length;i++) {
    const key=style.item(i)
    const value=style.getPropertyValue(key)
    if (value&&!resource.test(key+':'+value)) {
      properties.push(key+':'+value+(style.getPropertyPriority(key)?' !important':''))
    }
  }
  return properties.join(';')
}

function cssRules(rules:CSSRuleList,depth=0):string {
  if(depth>8) return ''
  return Array.from(rules,rule=>{
    if(rule instanceof CSSStyleRule) return rule.selectorText+'{'+clean(rule.style)+'}'
    if(rule instanceof CSSMediaRule && !resource.test(rule.conditionText)) {
      return '@media '+rule.conditionText+'{'+cssRules(rule.cssRules,depth+1)+'}'
    }
    return ''
  }).join('\n')
}

function populate(doc:Document,html:string) {
  // Template contents have no browsing context. Rebuild from an allow-list
  // rather than moving parsed nodes into the active frame.
  const template=document.createElement('template')
  template.innerHTML=html
  const fragment=doc.createDocumentFragment()
  const style=doc.createElement('style')
  const rules:string[]=[]
  let count=0
  function copy(source:Node,destination:Node,depth:number) {
    if(depth>128 || ++count>50000) throw new Error('页面层级或节点数量过多，请查看原文。')
    if(source.nodeType===Node.TEXT_NODE) {
      destination.appendChild(doc.createTextNode(source.textContent ?? ''))
      return
    }
    if(source instanceof SVGElement){
      if(!shapes.has(source.localName))return
      const shape=doc.createElementNS('http://www.w3.org/2000/svg',source.localName)
      for(const {name,value} of Array.from(source.attributes)){
        const paint=(name==='fill'||name==='stroke')&&/^url\(#[\w-]+\)$/.test(value)
        if(geometry.has(name)&&(paint||!resource.test(value)))shape.setAttribute(name,value)
      }
      for(const node of Array.from(source.childNodes))copy(node,shape,depth+1)
      destination.appendChild(shape)
      return
    }
    if(!(source instanceof HTMLElement)) return
    const tag=source.localName
    if(tag==='style') {
      const sheet=new CSSStyleSheet()
      sheet.replaceSync(source.textContent ?? '')
      rules.push(cssRules(sheet.cssRules))
      return
    }
    if(!allowed.has(tag)) return
    const element=doc.createElement(tag)
    const password=tag==='input'&&source.getAttribute('type')?.toLowerCase()==='password'
    if(password)element.setAttribute('type','password')
    for(const attr of Array.from(source.attributes)) {
      const {name,value}=attr
      if(password&&name==='value')continue
      if(attributes.has(name) || name.startsWith('data-')) element.setAttribute(name,value)
      if(name==='style') element.style.cssText=clean(source.style)
      if(tag==='img' && name==='src' && inlineImage.test(value)) element.setAttribute(name,value)
      if(tag==='input' && name==='type' && /^(text|email|search|number|radio|checkbox|range|color|date)$/i.test(value)) {
        element.setAttribute(name,value)
      }
    }
    if(tag==='button') element.setAttribute('type','button')
    if(tag==='input' || tag==='textarea') element.setAttribute('readonly','')
    for(const node of Array.from(source.childNodes)) copy(node,element,depth+1)
    destination.appendChild(element)
  }
  for(const node of Array.from(template.content.childNodes)) copy(node,fragment,0)
  style.textContent=rules.join('\n')
  doc.head.append(style)
  doc.body.replaceChildren(fragment)
}

type Props = {
  html:string
  active:boolean
  picking:boolean
  setPicking:(value:boolean)=>void
  showSource:()=>void
  escape:()=>void
  onQuote?:FileQuote
  reveal?:FileReveal
  actions:ContextAction[]
}

// Paths contain only sanitized tag names and sibling positions. Never evaluate
// a stored selector as arbitrary CSS or resolve it outside the sandbox.
function pathTo(element:Element) {
  const parts:string[]=[]
  while(element.parentElement&&element!==element.ownerDocument.body) {
    const parent=element.parentElement
    parts.unshift(element.localName+':nth-child('+(Array.prototype.indexOf.call(parent.children,element)+1)+')')
    element=parent
  }
  return ['body',...parts].join(' > ')
}

function follow(doc:Document,selector:string) {
  if(typeof selector!=='string'||selector.length>5000)return
  const parts=selector.split(' > ')
  if(parts.shift()!=='body'||parts.length>128)return
  let target:Element=doc.body
  for(const part of parts) {
    const match=/^([a-z0-9]+):nth-child\(([1-9]\d{0,4})\)$/.exec(part)
    if(!match||!allowed.has(match[1]))return
    const child=target.children.item(Number(match[2])-1)
    if(!child||child.localName!==match[1])return
    target=child
  }
  return target as HTMLElement
}

function detail(element:Element) {
  const rect=element.getBoundingClientRect()
  const id=element.id?'#'+element.id.slice(0,50):''
  const cls=!id && element.classList.length ? '.'+element.classList[0].slice(0,50):''
  const tag=element.localName+id+cls
  const size=Math.round(rect.width)+' × '+Math.round(rect.height)
  const text=elementDetails(element).label
  return {rect,tag,size,text,reference:tag+' ('+size+')'+(text?'「'+text+'」':'')}
}

export function StaticPage(props:Props) {
  const iframe=useRef<HTMLIFrameElement>(null)
  const position=useRef({x:0,y:0})
  const positioned=useRef<string|undefined>(undefined)
  const [doc,setDoc]=useState<Document>()
  const [error,failed]=useState('')
  const [missing,setMissing]=useState(false)
  const latest=useRef(props)
  latest.current=props
  const {active,picking,html,reveal}=props
  useLayoutEffect(()=>{
    if(!doc) return
    try {
      populate(doc,html)
      doc.defaultView?.scrollTo({left:position.current.x,top:position.current.y,behavior:'instant'})
    }
    catch { failed('此页面的内容过多或结构异常，请查看原文。') }
  },[doc,html])
  useLayoutEffect(()=>{
    setMissing(false)
    if(!active||!doc||!reveal?.selector)return
    const target=follow(doc,reveal.selector)
    if(!target||!target.getClientRects().length) {setMissing(true);return}
    const jump=()=>{
      if(positioned.current===reveal.token)return false
      positioned.current=reveal.token
      return true
    }
    if(reveal.offset!==undefined) {
      const range=sourceRange(target,target.textContent??'',reveal)
      if(!range||!range.getClientRects().length){setMissing(true);return}
      return markRange(target,range,jump)
    }
    // Viewport changes affect the element's dimensions, not its identity.
    const stable=(value:string)=>value.replace(/ \(\d+ × \d+\)/,'')
    if(reveal.text&&(typeof reveal.text!=='string'||stable(reveal.text)!==stable(detail(target).reference))) {setMissing(true);return}
    const style=target.style.cssText
    target.style.setProperty('outline','2px solid #555','important')
    target.style.setProperty('outline-offset','-2px','important')
    target.style.setProperty('box-shadow','inset 0 0 0 3px #fff9','important')
    if(jump())target.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})
    return ()=>{target.style.cssText=style}
  },[active,doc,html,reveal?.token,reveal?.selector,reveal?.offset,reveal?.text])
  useEffect(()=>{
    if(!doc) return
    const scrolled=()=>{
      const frame=doc.defaultView
      if(active&&frame&&frame.innerWidth)position.current={x:frame.scrollX,y:frame.scrollY}
    }
    const cancel=(e:Event)=>{e.preventDefault();e.stopPropagation()}
    const context=(e:MouseEvent)=>{
      cancel(e)
      if(!active || !iframe.current) return
      const origin=iframe.current.getBoundingClientRect()
      const point=new MouseEvent('contextmenu',{clientX:origin.left+e.clientX,clientY:origin.top+e.clientY})
      const el=elementAt(doc,e.clientX,e.clientY) ?? doc.body
      const {reference,text}=detail(el)
      const selection=selectionIn(doc.body)
      const selected=selection?.value
      const actions:ContextAction[]=[]
      if(props.onQuote) {
        const selector=pathTo(el)
        actions.push({label:'引用元素',icon:SquareDashedMousePointer,action:()=>{props.onQuote?.(reference,{selector,element:elementDetails(el)});props.setPicking(false)}})
        if(selection) actions.push({label:'引用所选文字',icon:Quote,action:()=>props.onQuote?.(selection.value,{offset:selection.offset,selector:'body'})})
      }
      if(selected || text)actions.push({label:selected?'复制所选文字':'复制元素文字',icon:TextSelect,
        action:()=>void copyText(selected || el.textContent?.trim() || text)})
      actions.push({label:'复制元素信息',icon:Copy,action:()=>void copyText(reference)},
        {label:'选取元素',icon:SquareDashedMousePointer,action:()=>props.setPicking(true)},
        {label:'查看原文',icon:CodeXml,action:props.showSource,separator:true},...props.actions)
      menuFor(point,actions)
    }
    function keyDown(e:KeyboardEvent) {
      if(!active) return
      if(e.key==='Escape') {
        cancel(e)
        if(document.querySelector('[role=menu]')||(!picking&&document.querySelector('.agent-dock[data-open=true]:not([hidden])'))) {
          window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))
        } else props.escape()
      }
      if(e.key==='Enter' || e.key===' ') cancel(e)
    }
    const down=(e:MouseEvent)=>{
      if(!active) return
      menuFor(new MouseEvent('contextmenu'),[])
      if(picking) e.preventDefault()
    }
    const block=['click','submit','auxclick','dragstart','dragover','drop','beforeinput','paste']
    block.forEach(type=>doc.addEventListener(type,cancel,true))
    doc.addEventListener('mousedown',down,true)
    doc.addEventListener('contextmenu',context,true)
    doc.addEventListener('scroll',scrolled,true)
    doc.addEventListener('keydown',keyDown,true)
    return ()=>{
      block.forEach(type=>doc.removeEventListener(type,cancel,true))
      doc.removeEventListener('mousedown',down,true)
      doc.removeEventListener('contextmenu',context,true)
      doc.removeEventListener('scroll',scrolled,true)
      doc.removeEventListener('keydown',keyDown,true)
    }
  },[doc,active,picking,props])

  useEffect(()=>{
    const surface=iframe.current?.parentElement
    if(!doc||!surface||!picking||!active)return
    let live=true
    const stop=inspectDocument(doc,(element,el)=>{
      if(!live)return
      if(element&&el){
        const value=detail(el).reference
        if(latest.current.onQuote)latest.current.onQuote(value,{selector:pathTo(el),element})
        else void copyText(value)
      }
      latest.current.setPicking(false)
    },surface)
    iframe.current?.focus({preventScroll:true})
    return ()=>{live=false;stop()}
  },[doc,picking,active])
  return <>
    {missing&&<p className="file-note" role="status">无法定位网页引用，原元素已更改或不可见。</p>}
    <div className="html-screen">
    {error ? <div className="file-fallback">{error}</div> :
      <iframe ref={iframe} title="静态网页预览" sandbox="allow-same-origin" srcDoc={shell} referrerPolicy="no-referrer"
        onLoad={e=>setDoc(e.currentTarget.contentDocument ?? undefined)}/>}
    </div>
  </>
}

