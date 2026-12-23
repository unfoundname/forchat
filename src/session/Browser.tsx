import { SettingsContext } from '../shared/settings'
import { useContext, useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { ArrowLeft, ArrowRight, Check, ChevronDown, Copy, Expand, Globe2, Link, Minimize2, RotateCw, Inspect, SquareArrowOutUpRight,
  SquareDashedMousePointer, X, type LucideIcon } from 'lucide-react'
import { IconButton, Menu } from '../shared/ui'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { ElementInspector, hitElement, snapshot } from './ElementInspector'
import './Browser.css'

export type Destination = { path: string; title: string; icon: LucideIcon }

interface Props {
  host: string
  pages: Destination[]
  tools: (restore:()=>void)=>ReactNode
  children: (path: string, open: (path:string) => void) => ReactNode
  close: () => void
  picking: boolean
  toggle: () => void
  quote: (name:string, detail?:string) => void
  expanded:boolean
  onExpandedChange:(expanded:boolean)=>void
  active:boolean
  initialPath?:string
  onPageChange?:(page:Destination)=>void
  openPage?:(path:string)=>void
}

// Only the current artifact's registered routes are available. No external requests.
function Address({ pages, page, host, open, openPage }: {
  pages: Destination[]; page: Destination; host:string; open:(path:string) => void; openPage?:Props['openPage']
}) {
  const input = useRef<HTMLInputElement>(null)
  const [value, edit] = useState<string>()
  const [active, select] = useState(-1)
  const [error, invalid] = useState(false)
  const base = 'preview://' + host
  const current = base + page.path
  const dismiss = () => { edit(undefined); select(-1); invalid(false) }
  useEffect(()=>{
    if(value===undefined)return
    const away=(e:Event)=>{
      const target=e.target
      if(target instanceof Element&&!target.closest('.context-menu')&&!input.current?.parentElement?.contains(target))dismiss()
    }
    document.addEventListener('pointerdown',away,true)
    return ()=>document.removeEventListener('pointerdown',away,true)
  },[value!==undefined])
  function choose(destination:Destination,newTab=false) {
    dismiss()
    input.current?.blur()
    if(newTab&&openPage)openPage(destination.path)
    else open(destination.path)
  }
  return <div className="browser-address" onBlur={e => {
    if(e.relatedTarget instanceof Element&&e.relatedTarget.closest('.context-menu'))return
    if (!e.currentTarget.contains(e.relatedTarget)) dismiss()
  }}>
    <Globe2 size={14}/>
    <input ref={input} aria-label="预览地址" autoComplete="off" spellCheck={false} value={value ?? current}
      onFocus={e => { if(value===undefined){edit(current); e.target.select()} }}
      onChange={e => { edit(e.target.value); select(-1); invalid(false) }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing) return
        if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
          e.preventDefault()
          const next = active < 0 ? (e.key === 'ArrowDown' ? 0 : pages.length-1)
            : (active + (e.key === 'ArrowDown' ? 1 : -1) + pages.length) % pages.length
          select(next)
          e.currentTarget.parentElement?.querySelectorAll('button[data-route]')[next]?.scrollIntoView({block:'nearest'})
        }
        if (e.key !== 'Enter') return
        e.preventDefault()
        const typed = e.currentTarget.value.trim()
        const match = active >= 0 ? pages[active] : pages.find(item =>
          [item.path,base + item.path,item.title].includes(typed))
        if (match) choose(match,e.ctrlKey||e.metaKey)
        else invalid(true)
      }}/>
    <IconButton label="预览页列表" icon={ChevronDown} size={14} aria-expanded={value !== undefined}
      onMouseDown={e => e.preventDefault()} onClick={() => {
        if (value !== undefined) { dismiss(); input.current?.blur() }
        else input.current?.focus()
      }}/>
    {value !== undefined && <div className="browser-routes" aria-label="可用预览页">
      {error && <p role="alert">仅支持当前交付物中的页面，请从下方选择。</p>}
      {pages.map(({path,title,icon:Icon},i) => <div key={path} className={'browser-route'+(active===i?' highlight':'')}
        onMouseDown={e=>{if(e.button===1)e.preventDefault()}}
        onAuxClick={e=>{if(e.button===1&&openPage)choose(pages[i],true)}}
        onContextMenu={e=>menuFor(e,[
          {label:'打开页面',icon:Globe2,action:()=>choose(pages[i])},
          ...(openPage?[{label:'在新标签页打开',icon:SquareArrowOutUpRight,action:()=>choose(pages[i],true)}]:[]),
          {label:'复制页面地址',icon:Link,action:()=>copyText(base+path)},
        ])}>
        <button data-route={path} title={title} aria-current={path === page.path ? 'page' : undefined}
          onClick={e=>choose(pages[i],e.ctrlKey||e.metaKey)}>
          <Icon size={15}/><span className="truncate">{title}</span><small className="truncate">{path}</small>
          {page.path === path && <Check size={13}/>}
        </button>
        {openPage&&<IconButton icon={SquareArrowOutUpRight} size={14} label={'在新标签页打开 '+title} onClick={()=>choose(pages[i],true)}/>}
      </div>)}
    </div>}
  </div>
}

export function Browser({host,pages,tools,children,close,picking,toggle,quote,active=true,
  expanded:full,onExpandedChange:expand,initialPath,onPageChange,openPage}:Props) {
  const [nav, navigate] = useState(()=>({ paths:[pages.find(item=>item.path===initialPath)?.path??pages[0].path], index:0 }))
  const page = pages.find(item => item.path === nav.paths[nav.index]) ?? pages[0]
  const expanded=active&&!!full
  const address='preview://'+host+page.path
  const inspecting=active&&picking
  const {previewZoom}=useContext(SettingsContext)
  const [scale, zoom] = useState(previewZoom)
  const [revision, refresh] = useState(0)
  const [target, setTarget] = useState<Element>()
  const frame = useRef<HTMLElement>(null)
  const savedScroll = useRef<{element:HTMLElement; top:number} | undefined>(undefined)
  const lastPage=useRef<string|undefined>(undefined)
  useEffect(()=>{
    const key=JSON.stringify([page.path,page.title])
    if(!onPageChange||lastPage.current===key)return
    lastPage.current=key
    onPageChange(page)
  },[page.path,page.title,onPageChange])
  useLayoutEffect(()=>{if(!inspecting)setTarget(undefined)},[inspecting])
  useLayoutEffect(()=>{setTarget(undefined)},[page.path,revision])

  function open(path:string) {
    if (path === page.path || !pages.some(p=>p.path===path)) return
    const paths = [...nav.paths.slice(0, nav.index+1),path].slice(-50)
    navigate({paths, index:paths.length-1})
  }
  function step(by:number) {
    navigate(prev => {
      const index = prev.index + by
      return prev.paths[index] ? {...prev,index} : prev
    })
  }
  function focusPreview() {
    if (!expanded) {
      const element = frame.current?.querySelector<HTMLElement>('.browser-page:not([hidden]) [data-scroll]')
      if (element) savedScroll.current = {element, top:element.scrollTop}
    }
    expand(!expanded)
  }
  useLayoutEffect(() => {
    const saved = savedScroll.current
    if (!active || expanded || !saved) return
    if (saved.element.offsetWidth) saved.element.scrollTop = saved.top
    savedScroll.current = undefined
  }, [expanded,active])

  useEffect(() => {
    if(!active)return
    function keyDown(e:KeyboardEvent) {
      const panel = frame.current
      if (e.defaultPrevented || e.isComposing || !panel?.offsetWidth || document.querySelector('dialog[open], [role=menu]')) return
      if (e.key === 'Escape') {
        if (panel.querySelector('.browser-routes')) {
          const focused = document.activeElement
          if (focused instanceof HTMLElement) focused.blur()
        } else if (inspecting) toggle()
        else if (document.querySelector('.agent-dock[data-open=true]:not([hidden])')) return
        else if (expanded) expand(false)
        else return
      } else if (e.altKey && (expanded || panel.contains(document.activeElement))
        && !(e.target instanceof Element&&e.target.closest('.agent-dock,input,textarea,[contenteditable=true]'))
        && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
        step(e.key === 'ArrowLeft' ? -1 : 1)
      } else return
      e.preventDefault()
      e.stopImmediatePropagation()
    }
    window.addEventListener('keydown', keyDown, true)
    return () => window.removeEventListener('keydown', keyDown, true)
  }, [active,expanded,inspecting,expand,toggle])

  function route(target:EventTarget|null) {
    const path=target instanceof Element?target.closest('[data-preview-href]')?.getAttribute('data-preview-href'):null
    return pages.find(p=>p.path===path)
  }
  function cite(element:Element) {
    const {name,detail}=snapshot(element,address,scale)
    setTarget(undefined)
    quote(name,detail)
  }
  function pageMenu(e:MouseEvent) {
    if(e.target instanceof HTMLInputElement||e.target instanceof HTMLTextAreaElement)return
    const link=route(e.target)
    const element=hitElement(e.target)
    const actions:ContextAction[]=[]
    if(link&&openPage)actions.push({label:'在新标签页打开',icon:SquareArrowOutUpRight,action:()=>openPage(link.path)})
    if(element) {
      const selected=window.getSelection()
      const text=selected?.containsNode(element,true)?selected.toString().trim():''
      const info=snapshot(element,address,scale)
      const copy=text||(element instanceof HTMLElement?element.innerText:element.textContent)?.trim()
      actions.push({label:'引用到会话',icon:SquareDashedMousePointer,action:()=>quote(info.name,info.detail)})
      if(!inspecting)actions.push({label:'检查元素',icon:Inspect,action:()=>{toggle();setTarget(element)}})
      if(copy)actions.push({label:text?'复制所选文本':'复制文本',icon:Copy,action:()=>copyText(copy)})
      actions.push({label:'复制元素路径',icon:Copy,action:()=>copyText(info.selector)})
    }
    actions.push({label:'复制页面地址',icon:Link,action:()=>copyText(address),separator:!!actions.length})
    if(nav.index)actions.push({label:'后退',icon:ArrowLeft,action:()=>step(-1)})
    if(nav.index<nav.paths.length-1)actions.push({label:'前进',icon:ArrowRight,action:()=>step(1)})
    actions.push({label:'刷新预览',icon:RotateCw,action:()=>refresh(n=>n+1)})
    actions.push({label:expanded?'还原预览':'放大预览',icon:expanded?Minimize2:Expand,action:focusPreview})
    menuFor(e,actions)
  }

  return <section className="artifact" aria-label="交付物预览" ref={frame} data-expanded={expanded}
    data-picking={inspecting} onContextMenu={pageMenu}>
    <div className="preview-bar">
      <page.icon size={16}/>
      <span className="truncate" title={page.title}>{page.title}</span>
      <span className="artifact-badge">预览</span>
      <span className="spacer"/>
      {tools(()=>expand(false))}
      {expanded && <IconButton label={picking ? '取消选取' : '引用到会话'} icon={SquareDashedMousePointer}
        aria-pressed={picking} onClick={toggle}/>}
      <IconButton label={expanded ? '还原预览' : '放大预览'} icon={expanded ? Minimize2 : Expand}
        onClick={focusPreview} size={16}/>
      <IconButton icon={X} label="关闭预览" onClick={close}/>
    </div>
    <nav className="browser-tools" aria-label="预览导航">
      <IconButton label="预览后退" icon={ArrowLeft} disabled={!nav.index} onClick={() => step(-1)} size={16}/>
      <IconButton label="预览前进" icon={ArrowRight} disabled={nav.index === nav.paths.length-1} onClick={() => step(1)} size={16}/>
      <IconButton label="刷新预览" icon={RotateCw} size={15} onClick={() => refresh(n=>n+1)}/>
      <Address key={page.path} pages={pages} page={page} host={host} open={open} openPage={openPage}/>
      <Menu label="预览缩放" className="browser-zoom" choices={[75,90,100,110,125,150].map(percent => ({
        label:percent+'%', selected:percent===scale, action:() => zoom(percent),
      }))}>{scale}%</Menu>
    </nav>
    {inspecting && <div className="select-tip"><span>点选要引用的内容</span><button onClick={toggle}>取消 <kbd>Esc</kbd></button></div>}
    <div key={revision} className={'preview-stage' + (inspecting ? ' picking' : '')}
      onPointerMove={e => { if (inspecting) setTarget(hitElement(e.target)) }}
      onPointerLeave={() => setTarget(undefined)}
      onFocusCapture={e=>{if(inspecting)setTarget(hitElement(e.target))}}
      onPointerDownCapture={e=>{if(inspecting&&e.button===0)e.preventDefault()}}
      onPointerUpCapture={e=>{
        if(!inspecting||e.button!==0)return
        const el=hitElement(e.target)
        if(el?.matches('button:disabled,input:disabled'))cite(el)
      }}
      onMouseDownCapture={e=>{if(e.button===1&&route(e.target))e.preventDefault()}}
      onAuxClickCapture={e=>{
        if(e.button!==1||inspecting)return
        const link=route(e.target)
        if(link&&openPage){e.preventDefault();e.stopPropagation();openPage(link.path)}
      }}
      onClickCapture={e => {
        if(!inspecting) {
          const link=(e.ctrlKey||e.metaKey)&&route(e.target)
          if(link&&openPage){e.preventDefault();e.stopPropagation();openPage(link.path)}
          return
        }
        e.preventDefault()
        e.stopPropagation()
        const el=hitElement(e.target)
        if(el)cite(el)
      }}>
      <div className="browser-content" style={{zoom:scale/100}}>
        {children(page.path,open)}
      </div>
      {inspecting&&target&&<ElementInspector element={target} scale={scale}/>}
    </div>
  </section>
}

