import { Activity, Fragment, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { ArrowDown, ArrowLeft, ArrowLeftRight, ArrowUp, ChevronDown, Ellipsis, Expand, GripVertical, Home, LayoutPanelTop, ListTree, Minimize2, PanelLeft, PanelRight, Plus, RotateCcw, Save, Trash2, Undo2, X } from 'lucide-react'
import type { Repository } from '../data/repositories'
import type { Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import type { Memory } from '../knowledge/model'
import type { Forest } from '../requirements/model'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { menuFor, type ContextAction } from '../shared/context'
import { useMedia, usePreference } from '../shared/preferences'
import { Workspace } from './Workspace'
import { DeskPanelBody } from './DeskPanels'
import { WritingPanel } from './WritingPanels'
import { usePanelDrag } from './usePanelDrag'
import {defaultLayout,hidePanel,normalize,panelRegistry,place,presets,weightsFor,
  type Arrangement,type Layout,type LayoutBook,type PanelId,type Side} from './layoutModel'
import './desk.css'

interface Props {
  monitor:Monitor;track:Monitor['select'];store:ConversationStore;repo:Repository;forest:Forest;memory:Memory
}

// A slot can change columns or disappear while a neighbour is focused.
// Preserve the panel's React identity, filters, undo history and reading position.
function PanelContent({id,root,shown,children}:{
  id:PanelId;root:RefObject<HTMLDivElement|null>;shown:boolean;children:ReactNode
}) {
  const [host]=useState(()=>document.createElement('div'))
  const positions=useRef(new Map<Element,[number,number]>())
  useLayoutEffect(()=>{
    host.style.display='contents'
    const scrolled=(event:Event)=>{
      const el=event.target
      if(el instanceof Element&&el.isConnected)positions.current.set(el,[el.scrollLeft,el.scrollTop])
    }
    host.addEventListener('scroll',scrolled,true)
    return ()=>{
      host.removeEventListener('scroll',scrolled,true)
      host.remove()
    }
  },[host])
  useLayoutEffect(()=>{
    const target=shown&&root.current?.closest('.workspace.desk')?.querySelector<HTMLElement>('[data-slot="'+id+'"] .desk-body')
    if(!target) {host.remove();return}
    if(host.parentElement===target)return
    target.appendChild(host)
    for(const [el,[x,y]] of positions.current) {
      if(host.contains(el))el.scrollTo(x,y)
      else positions.current.delete(el)
    }
  })
  return createPortal(<Activity mode={shown?'visible':'hidden'}>{children}</Activity>,host)
}

export function Desk(props:Props) {
  const {monitor,repo}=props
  const mobile=useMedia('(max-width:800px)')
  const root=useRef<HTMLDivElement>(null)
  const editor=useRef<{id:PanelId;field:HTMLElement}|undefined>(undefined)
  useLayoutEffect(()=>{
    const target=editor.current?.field
    if(target&&document.activeElement===target)target.scrollIntoView({block:'nearest',inline:'nearest'})
  },[mobile])
  const initial=defaultLayout(repo.id)
  const [library,save]=usePreference<LayoutBook>('layouts.'+repo.id,{current:initial,custom:[]})
  const [history,record]=useState<LayoutBook[]>([])
  const [focus,zoom]=useState<PanelId>()
  const [name,rename]=useState<string>()
  const all=[...presets,...library.custom]
  const current=library.current
  const layout=normalize(current.value,initial.value)
  const {columns}=layout
  const visible=columns.flat()
  const unknown=(Object.keys(panelRegistry) as PanelId[]).filter(id=>!visible.includes(id))
  const fullscreen=focus&&visible.includes(focus)?focus:undefined
  function locate(id:PanelId,preferEditor=false) {
    const panel=root.current?.closest('.workspace.desk')?.querySelector<HTMLElement>('[data-slot="'+id+'"]')
    if(!panel)return
    const field=preferEditor&&editor.current?.id===id?editor.current.field:null
    const node=field&&panel.contains(field)?field:panel.querySelector<HTMLElement>('.desk-handle,.desk-panel-head button')
    node?.focus({preventScroll:true})
    panel.scrollIntoView({block:mobile?'start':'nearest',inline:'nearest'})
  }
  // PanelContent places the editor during its layout effect. Restore focus in
  // the same commit, before a second Escape can move focus to the handle.
  const returnFocus=useRef<PanelId|undefined>(undefined)
  useLayoutEffect(()=>{
    const id=returnFocus.current
    returnFocus.current=undefined
    if(id)locate(id,true)
  },[fullscreen])
  function toggleFocus(id:PanelId) {
    returnFocus.current=id
    zoom(fullscreen?undefined:id)
  }
  function shortcuts(e:KeyboardEvent) {
    if(e.nativeEvent.isComposing||e.keyCode===229) { e.stopPropagation();return }
    if(e.defaultPrevented||name!==undefined||document.querySelector('dialog[open], [role=menu]'))return
    if(e.key==='Escape'&&fullscreen){
      e.preventDefault();e.stopPropagation();toggleFocus(fullscreen)
    }
    if(e.key==='F6'&&!e.altKey&&!e.metaKey&&!e.ctrlKey&&!fullscreen) {
      e.preventDefault();e.stopPropagation()
      const slot=(e.target as HTMLElement).closest<HTMLElement>('[data-slot]')?.dataset.slot
      const index=slot?visible.indexOf(slot as PanelId):e.shiftKey?0:-1
      locate(visible[(index+(e.shiftKey?-1:1)+visible.length)%visible.length])
    }
  }
  const saved=all.find(l=>l.id===current.id)
  const changed=JSON.stringify(normalize(saved?.value??initial.value,initial.value))!==JSON.stringify(layout)
  function apply(next:LayoutBook) {
    if(JSON.stringify(next)===JSON.stringify(library))return
    record(values=>[...values.slice(-19),library])
    save(next)
    zoom(undefined)
  }
  function commit(value:Arrangement){apply({...library,current:{...current,value}})}
  function load(preset:Layout){apply({...library,current:preset})}
  function undo() {
    if(history.length){save(history.at(-1)!);record(history.slice(0,-1));zoom(undefined)}
  }
  function add(id:PanelId,side:Side=columns[0].length<=columns[1].length?0:1) {
    commit(place(layout,id,side,columns[side].length))
  }
  const {grab,size}=usePanelDrag(layout,commit)
  const duplicate=all.some(l=>l.name===name?.trim())
  function saveCopy() {
    if(!name?.trim()||duplicate)return
    const copy={id:crypto.randomUUID(),name:name.trim(),value:layout}
    apply({current:copy,custom:[...library.custom,copy]})
    rename(undefined)
  }
  const isCustom=library.custom.some(l=>l.id===current.id)
  const commands:ContextAction[]=[
    {label:'另存布局',icon:Save,action:()=>rename('')},
    {label:monitor.deskHomes.includes(repo.id)?'恢复概览为项目首页':'设为项目首页',icon:Home,action:()=>monitor.toggleDeskHome(repo.id)},
    ...isCustom?[{label:'更新已存布局',icon:Save,disabled:!changed,action:()=>apply({...library,
      custom:library.custom.map(l=>l.id===current.id?{...current,value:layout}:l)})}]:[],
    {label:'左右互换',icon:ArrowLeftRight,disabled:!columns[1].length,action:()=>commit({...layout,
      columns:[columns[1],columns[0]],width:Math.min(55,100-layout.width)})},
    {label:'合并为一栏',icon:PanelLeft,disabled:!columns[1].length,action:()=>commit({...layout,columns:[visible,[]]})},
    {label:'撤销布局调整',icon:Undo2,disabled:!history.length,action:undo},
    {label:'恢复当前方案',icon:RotateCcw,disabled:!changed,action:()=>load(saved??initial)},
    {label:'恢复项目默认布局',icon:LayoutPanelTop,action:()=>load(initial)},
    ...isCustom?[{label:'移除已存方案',icon:Trash2,separator:true,action:()=>apply({
      current:{...initial,value:layout},custom:library.custom.filter(l=>l.id!==current.id)})}]:[],
  ]
  const toolbar=<div className="desk-heading" ref={root} onContextMenu={e=>menuFor(e,commands)}>
    <IconButton label="返回项目" icon={ArrowLeft} onClick={()=>monitor.browse({id:repo.id})}/>
    <button className="desk-name truncate" title={repo.project} onClick={()=>monitor.browse({id:repo.id})}>{repo.project}</button>
    <Menu label="切换工作台布局" className="desk-layout" align="left" choices={all.map(l=>({
      key:l.id,label:l.name,selected:l.id===current.id,action:()=>load(l),
    }))}><span className="truncate">{current.name}</span><ChevronDown size={14}/></Menu>
    {changed&&<small className="desk-edited">已调整</small>}
    <div className="spacer"/>
    {fullscreen?<button className="mod-button" onClick={()=>toggleFocus(fullscreen)}><Minimize2 size={15}/>还原</button>:<>
      {visible.length>1&&<Menu label="定位面板" className="icon-button desk-locate" choices={visible.map(id=>({
        label:panelRegistry[id].name,icon:panelRegistry[id].icon,action:()=>locate(id),
      }))}><ListTree size={16}/></Menu>}
      {unknown.length>0&&<Menu label="添加面板" className="desk-add" choices={unknown.map(id=>({
        label:panelRegistry[id].name,icon:panelRegistry[id].icon,action:()=>add(id),
      }))}><Plus size={16}/><span>添加面板</span></Menu>}
      <IconButton label="撤销布局调整" size={16} icon={Undo2} disabled={!history.length} onClick={undo}/>
      <Menu label="管理布局" className="icon-button" choices={commands}><Ellipsis size={17}/></Menu>
    </>}
    {name!==undefined&&<Dialog label="另存布局" className="desk-save" dismiss={()=>rename(undefined)}>
      <form onSubmit={e=>{e.preventDefault();saveCopy()}}>
        <input autoFocus aria-label="布局名称" placeholder="给这套布局起个名字" maxLength={32} value={name} onChange={e=>rename(e.target.value)}/>
        <footer><span>{duplicate?'已有同名方案，请更换名称':repo.project+' · '+visible.length+' 个面板'}</span>
          <button className="mod-button primary" disabled={!name.trim()||duplicate}>保存布局</button></footer>
      </form>
    </Dialog>}
  </div>

  function column(side:Side) {
    const items=fullscreen?[fullscreen]:columns[side]
    const other=side===0?1:0
    return <div className="desk-column" data-desk-column={side}>
      {items.map((id,index)=>{
        const {name:title,icon:Icon}=panelRegistry[id]
        const next=items[index+1]
        const single=visible.length===1
        const move=(to:number)=>commit(place(layout,id,side,to))
        const transfer=()=>commit(place(layout,id,other,columns[other].length))
        function keyboard(e:KeyboardEvent) {
          if(!e.altKey&&!e.shiftKey)return
          if(!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return
          e.preventDefault();e.stopPropagation()
          if(e.key==='ArrowUp'&&index>0)move(index-1)
          if(e.key==='ArrowDown'&&next)move(index+2)
          if(!single&&(e.key==='ArrowRight'&&!side||e.key==='ArrowLeft'&&side))transfer()
          requestAnimationFrame(()=>locate(id))
        }
        const toggle=()=>toggleFocus(id)
        const actions:ContextAction[]=[
          {label:fullscreen?'还原面板':'聚焦面板',icon:fullscreen?Minimize2:Expand,action:toggle},
          ...(fullscreen?[]:[
            {label:'上移面板',icon:ArrowUp,disabled:!index,action:()=>move(index-1)},
            {label:'下移面板',icon:ArrowDown,disabled:!next,action:()=>move(index+2)},
            {label:side?'移到左栏':'移到右栏',icon:side?PanelLeft:PanelRight,disabled:single,action:transfer},
            {label:'隐藏面板',icon:X,disabled:single,separator:true,action:()=>commit(hidePanel(layout,id))},
          ]),
        ]
        const ratio=(layout.weights[id]??1)/((layout.weights[id]??1)+(layout.weights[next]??1))
        return <Fragment key={id}>
          <section className="desk-panel" data-slot={id} aria-label={title+'面板'} style={{flexGrow:layout.weights[id]??1}}>
            <header className="desk-panel-head" onContextMenu={e=>menuFor(e,actions)} onDoubleClick={e=>{
              if(!(e.target as Element).closest('button'))toggle()
            }}>
              {!fullscreen&&<button className="desk-handle" title="拖动调整位置，或按 Alt 加方向键" aria-label={'移动'+title+'面板'}
                onPointerDown={e=>grab(e,id)} onKeyDown={keyboard}><GripVertical size={16}/></button>}
              <Icon size={16}/><h2>{title}</h2>
              <div className="spacer"/>
              <IconButton label={(fullscreen?'还原':'聚焦')+title+'面板'} icon={fullscreen?Minimize2:Expand} size={14} onClick={toggle}/>
              <Menu label={'管理'+title+'面板'} className="icon-button" choices={actions}><Ellipsis size={16}/></Menu>
            </header>
            <div className="desk-body"/>
          </section>
          {next&&<div className="desk-divider" role="separator" tabIndex={0} aria-orientation="horizontal"
            aria-label={'调整'+title+'面板高度'} aria-valuenow={Math.round(ratio*100)} title="拖动调整高度，双击均分"
            onPointerDown={e=>size(e,id,next)} onDoubleClick={()=>commit(weightsFor(layout,id,next,.5))}
            onKeyDown={e=>{
              if(!['ArrowUp','ArrowDown','Home'].includes(e.key))return
              e.preventDefault()
              commit(weightsFor(layout,id,next,e.key==='Home'?.5:ratio+(e.key==='ArrowUp'?-.06:.06)))
            }}/>}
        </Fragment>
      })}
    </div>
  }
  const second=!fullscreen&&!!columns[1].length&&column(1)
  return <div className="desk-host" onKeyDownCapture={shortcuts}
    onFocusCapture={event=>{
      const field=event.target
      const id=field.closest<HTMLElement>('[data-slot]')?.dataset.slot as PanelId|undefined
      if(id&&field.matches('input,textarea'))editor.current={id,field}
    }}>
    <Workspace header={toolbar} split="desk" sizing={{ratio:layout.width,initial:initial.value.width,
      change:width=>commit({...layout,width})}} panels={[{id:'desk',content:column(0)}]}
      companion={second}/>
    {visible.map(id=><PanelContent key={id} id={id} root={root} shown={!fullscreen||fullscreen===id}>
      {['chat','outline','knowledge','notes'].includes(id)?<WritingPanel id={id} {...props}/>:<DeskPanelBody id={id} {...props}/>}
    </PanelContent>)}
  </div>
}
