import { useEffect, useState, type MouseEvent, type ReactNode } from 'react'
import {
  ArrowLeft, ArrowRight, Copy, Minus, PanelLeft, Square, X, AppWindow, Link2, Plus, RotateCcw,
} from 'lucide-react'
import type { Monitor } from '../dispatch/model'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { PageTabs } from '../shared/PageTabs'
import { IconButton } from '../shared/ui'
import './desktop.css'

export type WindowControls = {
  minimize: () => Promise<void>
  toggleMaximize: () => Promise<void>
  close: () => Promise<void>
  onMaximized: (callback:(maximized:boolean)=>void) => () => void
}

type Props = {
  monitor: Pick<Monitor,'pages'|'newPage'>
  native?:boolean
  controls?:WindowControls
  children: ReactNode
  sidebar: ReactNode
  sidebarOpen: boolean
  compactMenu:boolean
  onSidebar: () => void
  back?: () => void
  forward?: () => void
}

export function Desktop({ monitor, children, sidebar, sidebarOpen, compactMenu,onSidebar, back, forward, native, controls }: Props) {
  const demo=native===undefined
  const [state, setState] = useState<'normal' | 'minimized' | 'closed'>('normal')
  const [maximized, setMaximized] = useState(false)
  useEffect(()=>controls?.onMaximized(setMaximized),[controls])
  const maximize = () => controls ? controls.toggleMaximize() : setMaximized(value => !value)
  const {pages,newPage}=monitor
  const hasTabs=pages.tabs.length>1
  function onChange() {
    if(sidebarOpen&&matchMedia('(max-width:800px)').matches)onSidebar()
  }
  function add() {
    newPage()
    onChange()
  }
  function menu(id:string):ContextAction[] {
    return [
      {label:'新建工作区标签页',icon:Plus,action:add},
      {label:'复制标签页',icon:Copy,action:()=>{pages.duplicate(id);onChange()}},
      {label:'复制页面链接',icon:Link2,action:()=>copyText(pages.link(id))},
      {label:'重新打开关闭的标签页',icon:RotateCcw,disabled:!pages.canReopen,action:()=>{pages.reopen();onChange()}},
    ]
  }
  function captionMenu(e:MouseEvent) {
    if((e.target as Element).closest('.window-actions,.page-tab'))return
    menuFor(e,menu(pages.active))
  }
  return <>
    <div className={'desktop' + (demo&&maximized ? ' maximized' : '')} data-native={native||undefined}
      data-caption-controls={!!controls||undefined} hidden={state !== 'normal'}>
      <header className="caption" data-tabs={hasTabs} onContextMenu={captionMenu}
        onDoubleClick={e => { if (demo&&(e.target as Element).matches('.caption,.work-tabs-strip,.page-tab-strip')) maximize() }}>
        <div className="caption-nav">
          <IconButton icon={PanelLeft} size={18} label={sidebarOpen ? '收起侧栏' : '展开侧栏'} onClick={onSidebar}
            aria-expanded={sidebarOpen}/>
          <div className="history-buttons">
            <IconButton icon={ArrowLeft} label="后退" disabled={!back} onClick={back} />
            <IconButton icon={ArrowRight} label="前进" disabled={!forward} onClick={forward} />
          </div>
        </div>
        {hasTabs?<PageTabs label="工作区标签页" className="work-tabs-strip" tabs={pages.tabs} active={pages.active}
          select={id=>{pages.select(id);onChange()}} close={pages.close} closeMany={pages.closeMany}
          reorder={pages.reorder} menu={menu} addLabel="新建工作区标签页" add={add}/>:
          <IconButton icon={Plus} className="work-tabs-start" size={16} label="新建工作区标签页" onClick={add}/>}
        <div className="spacer" onDoubleClick={demo?maximize:undefined}/>
        {(demo||controls)&&<div className="window-actions" role="group" aria-label="窗口控制">
          <IconButton icon={Minus} size={15} label="最小化" onClick={()=>controls?controls.minimize():setState('minimized')}/>
          <IconButton icon={maximized ? Copy : Square} size={maximized ? 14 : 13}
            label={maximized ? '还原窗口' : '最大化'} onClick={maximize}/>
          <IconButton icon={X} size={17} label="关闭窗口" onClick={()=>controls?controls.close():setState('closed')}/>
        </div>}
      </header>
      <div className="desktop-body" data-mobile-menu={compactMenu||undefined}>
        {sidebarOpen && sidebar}
        {children}
      </div>
    </div>
    {state !== 'normal' && <div className={'restore-screen ' + state}>
      <button className="restore" onClick={() => setState('normal')}>
        <AppWindow size={19}/>{state === 'minimized' ? '还原全局调度' : '重新打开全局调度'}
      </button>
    </div>}
  </>
}
