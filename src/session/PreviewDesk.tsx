import { useState, type ReactNode } from 'react'
import { LivePage } from '../shared/LivePage'
import { ArrowUpRight, Copy, Expand, FileText, History, Maximize2, Minimize2, Network, PanelRightClose, Search, X } from 'lucide-react'
import type { Run } from '../data/runs'
import type { FileItem } from '../files/files'
import { FileViewer, type FileAnchor } from '../files/FileViewer'
import { FileIcon } from '../files/FileList'
import { Diff } from '../project/Diff'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { PageTabs } from '../shared/PageTabs'
import { IconButton } from '../shared/ui'
import { sampleOf } from '../data/sessionSamples'
import { Artifact, destinations } from './Artifact'
import type { ConversationStore, Turn } from './model'
import { describePage, type PreviewTabs } from './previewTabs'
import './previewDesk.css'

function NewPage({desk,store,runs,turns}:{desk:PreviewTabs;store:ConversationStore;runs:Run[];turns:Turn[]}) {
  const [query,search]=useState('')
  const match=(text:string)=>text.toLowerCase().includes(query.toLowerCase().trim())
  const active=desk.current
  const files=new Map<string,FileItem>()
  for(const t of [...turns].reverse())for(const file of t.attachments??[])files.set(file.id,file)
  for(const r of [...runs].reverse())for(const f of store.filesFor(r.id))files.set(f.id,f)
  const listed=[...files.values()].filter(f=>match(f.name))
  const routes=active?destinations(active).filter(p=>match(p.title)):[] 
  const sources=runs.filter(r=>r!==active&&match(r.title+' '+sampleOf(r).artifactTitle))
  const matches=desk.closed.map(page=>describePage(page,runs)).filter(tab=>match(tab.title))
  return <div className="desk-start" data-scroll>
    <div className="desk-catalog">
      <label className="desk-filter"><Search size={16}/><input value={query} onChange={e=>search(e.target.value)}
        aria-label="搜索预览页和文件" placeholder="搜索预览页和文件"/></label>
      {matches.length>0&&<h3>最近关闭</h3>}
      {matches.slice(0,3).map(tab=><button key={tab.id} onClick={()=>desk.launch(desk.closed.find(p=>p.id===tab.id)!)}>
        <History size={15}/><span className="truncate">{tab.title}</span></button>)}
      {active&&routes.length>0&&<h3>当前交付物</h3>}
      {active&&routes.map(({path,icon:Icon,title})=><button key={path}
        onContextMenu={e=>menuFor(e,[{label:'打开预览',icon:ArrowUpRight,action:()=>desk.route(active.id,path)},
          {label:'复制页面名称',icon:Copy,action:()=>void copyText(title)}])}
        onClick={()=>desk.route(active.id,path)}>
        <Icon size={16}/><span className="truncate">{title}</span><ArrowUpRight size={13}/>
      </button>)}
      {sources.length>0&&<h3>其他运行</h3>}
      {sources.map(r=><button key={r.id} onClick={()=>desk.openRun(r.id)}><FileText size={15}/>
        <span className="truncate">{r.title}</span></button>)}
      {listed.length>0&&<h3>会话文件</h3>}
      {listed.map(f=><button key={f.id} title={f.path??f.name} onClick={()=>desk.viewFile(f)}
        onContextMenu={e=>menuFor(e,[{label:'打开文件',icon:FileText,action:()=>desk.viewFile(f)},
          {label:'复制文件名',icon:Copy,action:()=>void copyText(f.name)}])}>
        <FileIcon file={f} size={16}/><span className="truncate">{f.name}</span>
        <small>{f.resource==='delivery-files'?'交付':f.origin==='user'?'附件':f.origin==='agent'?'简报':'执行记录'}</small>
      </button>)}
      {!listed.length&&!matches.length&&!routes.length&&!sources.length&&<p>没有匹配的预览页或文件</p>}
    </div>
  </div>
}

type Props={
  desk:PreviewTabs;store:ConversationStore;runs:Run[];turns:Turn[]
  track:(run:Run,worker?:string)=>void;started:(run:Run)=>void;revise:()=>void
  quote:(name:string,details?:string)=>void
  quoteFile:(file:FileItem,selection:string,anchor?:FileAnchor)=>void
  dock?:ReactNode
}
export function PreviewDesk({desk,store,runs,turns,track,started,revise,quote,quoteFile,dock}:Props) {
  const multiple=desk.pages.length>1||desk.activeTab?.kind!=='browser'
  const tabs=desk.pages.map(p=>describePage(p,runs))
  const menu=(id:string)=>{
    const page=desk.pages.find(p=>p.id===id)!
    const name=tabs.find(t=>t.id===id)!.title
    const source=runs.find(r=>r.id===page.runId)
    const actions:ContextAction[]=[
      {label:'复制标题',icon:Copy,action:()=>void copyText(name)},
      {label:desk.expanded?'还原预览':'放大预览',icon:Expand,action:()=>{desk.select(id);desk.maximize(!desk.expanded)}},
    ]
    if(page.kind==='browser')actions.unshift({label:'复制标签页',icon:Copy,action:()=>desk.route(page.runId,page.path??'/document')})
    if(source)actions.push({label:'定位运行',icon:Network,action:()=>track(source,page.kind==='file'?page.file.workerId:undefined)})
    actions.push({label:'收起预览区',icon:PanelRightClose,action:desk.hide})
    return actions
  }
  const last=desk.closed[0]
  const packed=desk.asset?'file':multiple&&desk.activeTab?.kind==='browser'&&
    !['review','feedback'].includes(desk.current?.status??'')&&!store.accepted.includes(desk.current?.id??'')?'browser':undefined
  return <div className="preview-desk" data-expanded={desk.expanded} data-multiple={multiple} data-packed={packed}>
    {multiple&&<div className="desk-tabs">
      <PageTabs label="预览标签页" tabs={tabs} active={desk.active} select={desk.select} close={desk.close}
        reorder={desk.reorder} add={desk.add} menu={menu} closeMany={desk.closeMany} addLabel="新建预览标签页"
        reopen={last?()=>desk.launch(last):undefined}/>
      {(desk.activeTab?.kind==='home'||desk.activeTab?.kind==='diff')&&<IconButton icon={desk.expanded?Minimize2:Maximize2} size={15}
        label={desk.expanded?'还原预览':'放大预览'} onClick={()=>desk.maximize(!desk.expanded)}/>}
      <IconButton icon={PanelRightClose} label="收起预览区" size={15} onClick={desk.hide}/>
    </div>}
    {desk.pages.map(page=>{
      const active=desk.active===page.id
      const run=runs.find(item=>item.id===page.runId)
      const close=()=>desk.closeContent(page.id)
      const maximized={expanded:active&&desk.expanded,onExpandedChange:desk.maximize,active:active&&!desk.collapsed}
      return <LivePage key={page.id} active={active}>
        {page.kind==='file'?<FileViewer file={page.file} close={close} {...maximized}
          reveal={desk.reveal?.id===page.file.id?desk.reveal:undefined}
          onQuote={(text,anchor)=>quoteFile(page.file,text,anchor)}/>:
        page.kind==='home'?<NewPage desk={desk} store={store} runs={runs} turns={turns}/>:
        !run?<button onClick={close}><X size={14}/>关闭已失效预览</button>:
        page.kind==='diff'?<Diff review={page.review} run={run} close={close} locate={track}/>:
        <Artifact run={run} picking={active&&desk.picking} toggle={()=>desk.pick(!desk.picking)}
          quote={quote} close={close} accepted={store.accepted.includes(run.id)} accept={()=>store.accept(run)}
          revise={revise} store={store} started={started} {...maximized} initialPath={page.path}
          openPage={path=>desk.route(run.id,path)} onPageChange={dest=>desk.update(page.id,dest)}
          add={multiple?undefined:desk.add}/>}
      </LivePage>
    })}
    {desk.expanded&&dock}
  </div>
}

