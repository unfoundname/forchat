import { useLayoutEffect, useRef } from 'react'

const actionable='button,a,input,textarea,select,summary,[role="button"]'
const compact=(s:string|null|undefined)=>s?.trim().replace(/\s+/g,' ')??''

/** A drawn icon inside a control belongs to the control. A paragraph or heading
 * inside a section, on the other hand, is individually addressable. */
export function hitElement(target:EventTarget|null) {
  if(!(target instanceof Element))return
  const page=target.closest('.browser-page:not([hidden])')
  if(!page || target===page)return
  const button=target.closest(actionable)
  if(button&&page.contains(button))return button
  if(target instanceof SVGElement)return target.closest('svg')??target
  if(target.matches('.wave i'))return target.closest('.wave')??target
  return target
}

function elementPath(element:Element) {
  const parts:string[]=[]
  let node:Element|null=element
  while(node?.parentElement && !node.matches('.browser-page')) {
    const tag=node.localName
    const siblings=Array.from(node.parentElement.children).filter(child=>child.localName===tag)
    const suffix=siblings.length>1?':nth-of-type('+(siblings.indexOf(node)+1)+')':''
    const classes=[...node.classList].slice(0,2).map(name=>'.'+CSS.escape(name)).join('')
    parts.unshift(tag+classes+suffix)
    node=node.parentElement
  }
  return parts.join(' > ')
}

const names:Record<string,string>={
  p:'段落',h2:'标题',h3:'小节标题',time:'时间',input:'输入框',textarea:'输入框',
  article:'正文',button:'按钮',figure:'图片',svg:'图形',ol:'列表',li:'列表项',
  summary:'摘要',details:'详情',section:'章节',form:'输入栏',figcaption:'图注',
}
function elementName(element:Element) {
  const label=element.getAttribute('data-ref')
  if(label) return label.endsWith('的消息')?label+'「'+compact(element.textContent).slice(0,30)+'」':label
  const parent=element.closest('[data-ref]')?.getAttribute('data-ref')
  if(element.matches('.preview-photo .landscape')&&parent)return parent
  const hint=element.getAttribute('aria-label')||element.getAttribute('alt')
  if(hint)return hint
  const text=compact(element.textContent)
  if(element.matches(actionable+',h2,h3')&&text)return text.slice(0,36)
  const kind=names[element.localName]??'区域'
  if(parent)return parent+' · '+kind
  return text?kind+'「'+text.slice(0,28)+'」':kind
}

function dimensions(element:Element,scale:number) {
  const bounds=element.getBoundingClientRect()
  return Math.round(bounds.width*100/scale)+' × '+Math.round(bounds.height*100/scale)
}

export function snapshot(element:Element,address:string,scale:number) {
  const name=elementName(element)
  const text=compact(element.textContent).slice(0,160)
  const selector=elementPath(element)
  const detail=[address,selector,dimensions(element,scale)+' px',text&&text!==name?text:''].filter(Boolean).join('\n')
  return {name,text,selector,detail}
}

/** Keep measurement outside the zoomed subtree. Clip to the actual scrollports
 * so a large selection never covers the toolbar, footer or neighboring panes. */
export function ElementInspector({element,scale}:{element:Element;scale:number}) {
  const outline=useRef<HTMLDivElement>(null)
  const label=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    const box=outline.current!, badge=label.current!
    const stage=box.parentElement!
    const scroller=element.closest('[data-scroll]')
    let frame=0
    function measure() {
      frame=0
      const container=stage.getBoundingClientRect()
      const bounds=element.getBoundingClientRect()
      const clip=scroller?.getBoundingClientRect()??container
      const left=Math.max(container.left,bounds.left,clip.left)
      const right=Math.min(container.right,bounds.right,clip.right)
      const top=Math.max(container.top,bounds.top,clip.top)
      const bottom=Math.min(container.bottom,bounds.bottom,clip.bottom)
      const hidden=left>=right||top>=bottom||!element.isConnected
      box.hidden=badge.hidden=hidden
      if(hidden)return
      const x=left-container.left
      const y=top-container.top
      const height=bottom-top
      Object.assign(box.style,{
        left:x+stage.scrollLeft+'px',top:y+stage.scrollTop+'px',
        width:right-left+'px',height:height+'px',
      })
      badge.lastElementChild!.textContent=dimensions(element,scale)
      const by=y>badge.offsetHeight+8 ? y-badge.offsetHeight-5 :
        Math.min(y+height+5,container.height-badge.offsetHeight-5)
      const bx=Math.max(5,Math.min(x,container.width-badge.offsetWidth-5))
      badge.style.left=bx+stage.scrollLeft+'px'
      badge.style.top=by+stage.scrollTop+'px'
    }
    const update=()=>{ if(!frame)frame=requestAnimationFrame(measure) }
    const observer=new ResizeObserver(update)
    observer.observe(element)
    observer.observe(stage)
    stage.addEventListener('scroll',update,true)
    measure()
    return ()=>{
      observer.disconnect()
      cancelAnimationFrame(frame)
      stage.removeEventListener('scroll',update,true)
    }
  },[element,scale])
  return <>
    <div ref={outline} className="inspect-outline" aria-hidden="true"/>
    <div ref={label} className="inspect-label" aria-hidden="true">
      <b>{element.localName}</b><span className="truncate">{elementName(element)}</span><small/>
    </div>
  </>
}
