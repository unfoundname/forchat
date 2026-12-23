import { useEffect,useLayoutEffect,useRef,useState } from 'react'
import { Archive, ArchiveRestore, BookOpen, ChevronDown, ChevronRight, Copy, FilePlus2, FolderClosed, MessageSquare, Pencil, Pin, PinOff, Search, SquareArrowOutUpRight, X } from 'lucide-react'
import { Glyph,type GlyphName } from '../shared/Glyph'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { PageTabs } from '../shared/PageTabs'
import { Dialog, IconButton, Menu } from '../shared/ui'
import { Workspace } from '../workspace/Workspace'
import { type Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import type { Entry } from './entries'
import { today,type Memory } from './model'
import './knowledge.css'

const icons: Record<Entry['kind'],GlyphName>={'偏好记忆':'compass','项目知识':'book','参考资料':'document','工作经验':'archive'}
const kinds=Object.keys(icons) as Entry['kind'][]
type Props={memory:Memory; monitor:Monitor; store:ConversationStore}

function Edit({entry,save,cancel,scopes}:{entry:Entry;save:(item:Entry)=>void;cancel:()=>void;scopes:string[]}) {
  const [value,write]=useState(entry)
  const [tags,setTags]=useState(value.tags.join('，'))
  return <form className="mod-form memory-form" onSubmit={e=>{
    e.preventDefault()
    if(!value.title.trim()||!value.body.trim())return
    save({...value,title:value.title.trim(),body:value.body.trim(),tags:[...new Set(tags.split(/[,，、\s]+/).filter(Boolean))],date:today()})
  }}>
    <label>标题<input maxLength={60} placeholder="给这条知识命名" value={value.title} onChange={e=>write({...value,title:e.target.value})}/></label>
    <div className="memory-two">
      <label>类型<select value={value.kind} onChange={e=>write({...value,kind:e.target.value as Entry['kind']})}>
        {kinds.map(k=><option key={k}>{k}</option>)}
      </select></label>
      <label>可用范围<select value={value.scope} onChange={e=>write({...value,scope:e.target.value,source:undefined})}>
        {scopes.map(s=><option key={s}>{s}</option>)}
      </select></label>
    </div>
    <label>正文<textarea rows={7} placeholder="记录偏好、项目约定或工作经验" value={value.body} onChange={e=>write({...value,body:e.target.value})}/></label>
    <label>标签<input value={tags} placeholder="多个标签用逗号分隔" onChange={e=>setTags(e.target.value)}/></label>
    <div className="mod-actions"><button type="button" className="mod-button" onClick={cancel}>取消</button>
      <button className="mod-button primary" disabled={!value.title.trim()||!value.body.trim()}>保存</button></div>
  </form>
}

export function Knowledge({memory,monitor,store}:Props) {
  const scopes=['全局',...store.projects]
  const current=memory.entries.find(e=>e.id===monitor.item)
  const [kind,selectKind]=useState('')
  const [scope,selectScope]=useState('')
  const [archive,setArchive]=useState(current?.archived??false)
  const [text,setText]=useState('')
  const [edit,setEdit]=useState<Entry>()
  const [cite,setCite]=useState<Entry>()
  const [opened,setOpened]=useState<string[]>([])
  const reading=useRef<HTMLDivElement>(null)
  const offsets=useRef(new Map<string,number>())
  const tabs=opened.flatMap(id=>memory.entries.find(e=>e.id===id&&e.archived===current?.archived)??[])
  if(current&&!tabs.includes(current))tabs.push(current)
  useLayoutEffect(()=>{
    if(!current)return
    const el=reading.current!
    el.scrollTop=offsets.current.get(current.id)??0
    setOpened(ids=>ids.includes(current.id)?ids:[...ids,current.id])
  },[current?.id])
  const source=store.records.find(r=>r.id===current?.source)
  const rows=memory.entries.filter(e=>e.archived===archive && (!kind||e.kind===kind) && (!scope||e.scope===scope) &&
    [e.title,e.body,e.scope,...e.tags].join(' ').toLowerCase().includes(text.trim().toLowerCase()))
    .sort((a,b)=>Number(b.pinned)-Number(a.pinned)||b.date.localeCompare(a.date))
  function open(id?:string) {monitor.openTool('knowledge',id)}
  function close(ids:string[]) {
    setOpened(old=>old.filter(id=>!ids.includes(id)))
    if(!current||!ids.includes(current.id))return
    const remaining=tabs.filter(e=>!ids.includes(e.id))
    open(remaining[Math.min(tabs.indexOf(current),remaining.length-1)]?.id)
  }
  function archiveEntry(entry:Entry) {
    close([entry.id])
    memory.save({...entry,archived:!entry.archived})
  }
  function actions(entry:Entry,fromSheet=false):ContextAction[] {
    const sourceRun=store.records.find(r=>r.id===entry.source)
    const actions:ContextAction[]=[]
    if(!fromSheet&&entry!==current)actions.push({label:'打开知识',icon:BookOpen,action:()=>open(entry.id)})
    if(!fromSheet)actions.push({label:'在新标签页打开',icon:SquareArrowOutUpRight,action:()=>monitor.newPage({tool:'knowledge',item:entry.id})})
    if(!entry.archived)actions.push({label:'引用到会话',icon:MessageSquare,action:()=>setCite(entry)})
    if(sourceRun)actions.push({label:'打开来源会话',icon:MessageSquare,action:()=>monitor.discuss(sourceRun)})
    if(entry.scope!=='全局'&&store.projects.includes(entry.scope))actions.push({
      label:'打开所属项目',icon:FolderClosed,action:()=>monitor.openProject(entry.scope),
    })
    return [...actions,
      {label:'编辑知识',icon:Pencil,separator:!!actions.length,action:()=>setEdit(entry)},
      {label:'复制正文',icon:Copy,action:()=>void copyText(entry.body)},
      {label:entry.pinned?'取消置顶':'置顶',icon:entry.pinned?PinOff:Pin,action:()=>memory.save({...entry,pinned:!entry.pinned})},
      {label:entry.archived?'恢复知识':'归档',icon:entry.archived?ArchiveRestore:Archive,separator:true,action:()=>archiveEntry(entry)},
    ]
  }
  function reset() {setText('');selectKind('');selectScope('')}
  useEffect(()=>{
    if(current) setArchive(current.archived)
    function key(e:KeyboardEvent) {
      if(e.key==='Escape'&&current&&!document.querySelector('dialog[open],[role=menu]')) open()
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  },[current,monitor])
  function newEntry() {
    setEdit({id:crypto.randomUUID(),title:'',date:today(),kind:kind as Entry['kind']||'项目知识',
      scope:scope||'全局',tags:[],archived:false,pinned:false,body:''})
  }
  const heading=<>
    <header className="mod-head"><h1>知识库</h1>
      <span className="mod-muted">{rows.length}</span><span className="spacer"/>
      <IconButton label={archive?'返回知识库':'已归档'} icon={Archive} aria-pressed={archive}
        onClick={()=>{open();setArchive(!archive);reset()}}/>
      <button className="mod-button primary" onClick={newEntry}><FilePlus2 size={16}/>新建</button>
    </header>
    <div className="mod-rail memory-filter">
      <label className="mod-search" data-no-context><Search size={15}/><input aria-label="搜索标题、正文和标签" placeholder="搜索标题、正文和标签" value={text}
        onChange={e=>{setText(e.target.value);if(current)open()}}/></label>
      {(text || kind || scope) && <IconButton icon={X} label="清除筛选" onClick={reset}/>}
      <Menu label="知识范围" className="mod-button" choices={['',...scopes].map(s=>({
        label:s||'全部范围',selected:s===scope,action:()=>{selectScope(s);open()},
      }))}><FolderClosed size={15}/><span className="truncate">{scope||'全部范围'}</span><ChevronDown size={13}/></Menu>
    </div>
    <div className="mod-rail memory-tabs">
      {['',...kinds].map(k=><button key={k} aria-pressed={k===kind} onClick={()=>{open();selectKind(k)}}>{k||'全部'}</button>)}
    </div>
  </>
  const content=<div className="memory-list mod-pad">
    {archive && <span className="mod-label">归档记录</span>}
    {rows.map(entry=><button key={entry.id} className="mod-row" aria-pressed={entry===current}
      onContextMenu={event=>menuFor(event,actions(entry))}
      onMouseDown={e=>{if(e.button===1)e.preventDefault()}}
      onAuxClick={e=>{if(e.button===1)monitor.newPage({tool:'knowledge',item:entry.id})}}
      onClick={e=>e.ctrlKey||e.metaKey?monitor.newPage({tool:'knowledge',item:entry.id}):open(entry===current?undefined:entry.id)}>
      <Glyph glyph={icons[entry.kind]}/>
      <span className="mod-row-copy"><b className="truncate">{entry.title}</b>
        <small className="truncate">{entry.body.split('\n')[0]}</small></span>
      {entry.pinned && <Pin size={14} aria-label="置顶"/>}
      <small className="entry-scope truncate" title={entry.scope}>{entry.scope}</small><time>{entry.date}</time><ChevronRight size={15}/>
    </button>)}
    {!rows.length && <p className="mod-empty">{archive?'暂无归档记录':'没有匹配的知识'}</p>}
  </div>
  const side=current && <article className="mod-side memory-sheet">
    {tabs.length>1&&<PageTabs label="打开的知识" tabs={tabs.map(e=>({id:e.id,title:e.title,icon:BookOpen}))}
      active={current.id} select={open} close={id=>close([id])} closeMany={close} reorder={setOpened}
      menu={id=>actions(tabs.find(e=>e.id===id)!,true)}/>}
    <div className="mod-title" onContextMenu={event=>menuFor(event,actions(current,true))}>
      <span className="mod-muted">{current.kind}</span><div className="spacer"/>
      <IconButton icon={current.pinned?PinOff:Pin} label={current.pinned?'取消置顶':'置顶'} onClick={()=>memory.save({...current,pinned:!current.pinned})}/>
      <IconButton icon={Pencil} label="编辑知识" onClick={()=>setEdit(current)}/>
      <IconButton icon={archive?ArchiveRestore:Archive} label={archive?'恢复知识':'归档'} onClick={()=>archiveEntry(current)}/>
      <IconButton icon={X} label="关闭知识" onClick={()=>open()}/>
    </div>
    <div className="mod-scroll" key={current.id} ref={reading} onScroll={e=>offsets.current.set(current.id,e.currentTarget.scrollTop)} onContextMenu={event=>{
      if(!window.getSelection()?.toString())menuFor(event,actions(current,true))
    }}>
      <div className="memory-icon"><Glyph glyph={icons[current.kind]}/></div>
      <h2>{current.title}</h2>
      <div className="memory-facts"><span>{current.scope}</span><time>{current.date}</time></div>
      <p className="memory-body">{current.body}</p>
      <div className="memory-tags">{current.tags.map(tag=><button key={tag} className="mod-button"
        onContextMenu={event=>menuFor(event,[
          {label:'查找同标签知识',icon:Search,action:()=>{reset();setText(tag);open()}},
          {label:'复制标签',icon:Copy,action:()=>void copyText(tag)},
        ])}
        onClick={()=>{reset();setText(tag);open()}}>{tag}</button>)}</div>
      {source && <button className="mod-button memory-source" onClick={()=>monitor.discuss(source)}>
        <MessageSquare size={15}/>来源会话<span className="truncate">{source.title}</span><ChevronRight size={14}/>
      </button>}
    </div>
    {!archive && <footer><button className="mod-button primary" onClick={()=>setCite(current)}><MessageSquare size={15}/>引用到会话</button></footer>}
  </article>

  return <>
    <Workspace header={heading} panels={[{id:'knowledge',content}]} split="preview" companion={side}/>
    {edit && <Dialog className="memory-dialog" label={edit.title?'编辑知识':'新建知识'} dismiss={()=>setEdit(undefined)}>
      <Edit scopes={scopes} entry={edit} save={entry=>{memory.save(entry);setEdit(undefined);reset();setArchive(entry.archived);open(entry.id)}}
        cancel={()=>setEdit(undefined)}/>
    </Dialog>}
    {cite && <Dialog label="选择引用会话" dismiss={()=>setCite(undefined)}>
      <div className="memory-sessions">
        {store.list.filter(s=>cite.scope==='全局'||cite.scope===s.project).map(s=>
          <button key={s.id} className="mod-row" onClick={()=>monitor.citeEntry(s.id,cite)}>
            <MessageSquare size={15}/><span className="truncate">{s.title}</span><span className="spacer"/>
            <small className="mod-muted">{s.project}</small>
          </button>)}
      </div>
    </Dialog>}
  </>
}

