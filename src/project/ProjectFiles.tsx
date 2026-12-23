import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type ReactNode } from 'react'
import { ChevronRight, ChevronsDownUp, FileX2, FolderClosed, FolderOpen, RefreshCw, Search, X, Copy, FilePlus2, PanelRightOpen, ListFilter } from 'lucide-react'
import { FileIcon } from '../files/FileList'
import { useFileTabs, pathActions, type Preview, type OpenPreview, type FileActions } from './ProjectFileTabs'
import { copyText, menuFor } from '../shared/context'
import type { Monitor } from '../dispatch/model'
import { fileKind, fileSize, type FileItem } from '../files/files'
import { openFolderFile } from '../files/folderAnchors'
import { IconButton } from '../shared/ui'
import type { ConversationStore } from '../session/model'
import type { Repository } from '../data/repositories'
import { inProject } from './versionModel'
import { workerKey } from './useRepository'
import { FolderPicker } from './FolderPicker'
import {
  connectFolder, disconnectFolder, fileError, isLocalRepository, linkedFolder, sampleFolder, subscribeFolders,
  type LocalEntry, type SelectedFolder,
} from './local'
import './files.css'

type Props = {
  repo:Repository
  store:ConversationStore
  branch:string
  openSession:Monitor['openSession']
  track:Monitor['select']
  active:boolean
}
type Reuse = (path:string,background:boolean)=>boolean
type FolderState = { list?:LocalEntry[]; error?:string }
type FileMeta = { producer:string; kind:string; size:number }
const kinds:Record<string,string> = {
  ts:'TypeScript',tsx:'React 组件',js:'JavaScript',jsx:'React 组件',css:'样式表',
  md:'Markdown',txt:'纯文本',sql:'SQL',json:'JSON',csv:'表格',html:'HTML',pdf:'PDF',
}
function typeLabel(name:string, file?:FileItem) {
  const ext = name.includes('.') ? name.split('.').at(-1)!.toLowerCase() : ''
  if (Object.hasOwn(kinds,ext)) return kinds[ext]
  if (!file) return ext.toUpperCase() || '文件'
  const formats = {image:'图片',video:'视频',audio:'音频',pdf:'PDF',text:'文本',file:'文件'}
  return formats[fileKind(file)]
}

function Metadata({meta}:{meta:FileMeta}) {
  return <span className="directory-meta">
    <small>{fileSize(meta.size)}</small>
    <small className="truncate">{meta.producer}</small>
    <small>{meta.kind}</small>
  </span>
}

function ColumnNames() {
  return <div className="directory-meta column-names" aria-hidden="true">
    <small>大小</small><small>来源</small><small>类型</small>
  </div>
}

// Only the built-in demo has a patch index. Never descend through a selected
// local directory to populate metadata or the initial expanded paths.
function exampleIndex(repo:Repository, branchName:string) {
  const branch = repo.branches.find(b => b.name === branchName)
  if (!branch || isLocalRepository(repo)) return
  const main = repo.branches.find(b => b.name === 'main')
  const base = main?.commits.findIndex(c=>c.hash===branch.base) ?? -1
  const inherited = base<0 ? [] : main!.commits.slice(base)
  const files = new Map<string,{runId:string;workerId:string;size:number}>()
  const paths = new Set<string>()
  const seen = new Set<string>()
  for (const patch of [...branch.changes,...branch.commits.flatMap(c=>c.files),...inherited.flatMap(c=>c.files)]) {
    if (seen.has(patch.path)) continue
    seen.add(patch.path)
    if (!patch.after) continue
    files.set(patch.path,{runId:patch.runId,workerId:patch.workerId,size:new Blob([patch.after]).size})
    if (files.size <= 4) {
      let path = ''
      for (const part of patch.path.split('/').slice(0,-1)) {
        path = path ? path + '/' + part : part
        paths.add(path)
      }
    }
  }
  return {files,paths}
}
type FlatEntry = { key:string; entry?:LocalEntry; depth:number; message?:string }
const byName = (a:LocalEntry,b:LocalEntry) => a.kind === b.kind ?
  a.name.localeCompare(b.name, 'zh', {numeric:true}) : a.kind === 'directory' ? -1 : 1

/** Only descend into expanded folders. The filter uses already loaded names
 * rather than crawling unrelated directories when a search is typed. */
function FolderTree({root,query,selected,open,controls,example,workers,reuse,repo,branch}:{
  repo:Repository;branch:string
  root:SelectedFolder;query:string;selected?:string;open:OpenPreview;controls:ReactNode;reuse:Reuse
  example:ReturnType<typeof exampleIndex>; workers:Map<string,string>
}) {
  const [cache,update] = useState(new Map<string,FolderState>())
  const [expanded,expand] = useState(new Set<string>())
  const [limit,setLimit] = useState(120)
  const [notice,setNotice] = useState('')
  const ticket = useRef(0)

  async function load(path:string,folder:SelectedFolder) {
    update(old=>new Map(old).set(path,{}))
    try {
      const entries = await folder.list()
      update(old=>new Map(old).set(path,{list:entries.sort(byName)}))
    } catch (error) {
      update(old=>new Map(old).set(path,{error:fileError(error)}))
    }
  }
  useEffect(()=>{
    let active = true
    async function initialize() {
      if (!active) return
      if (!example) return load('',root)
      const known = new Map<string,FolderState>()
      async function index(path:string,dir:SelectedFolder) {
        const list = (await dir.list()).sort(byName)
        known.set(path,{list})
        for (const entry of list) if (entry.kind==='directory') {
          await index(path ? path+'/'+entry.name : entry.name,entry)
        }
      }
      await index('',root)
      if (active) {
        update(known)
        expand(new Set(example.paths))
      }
    }
    void Promise.resolve().then(initialize)
    return ()=>{ active=false; ticket.current++ }
  },[root,example])

  const rows:FlatEntry[] = []
  function collect(path:string, depth:number) {
    const state = cache.get(path)
    if (!state?.list?.length) {
      const message = state?.error ?? (state?.list ? '没有可显示的文件' : '正在读取目录…')
      if (!query) rows.push({key:path+'/',depth,message})
      return
    }
    for (const entry of state.list) {
      const key = path ? path+'/'+entry.name : entry.name
      if (!query || ((!example || entry.kind==='file') && key.toLowerCase().includes(query))) {
        rows.push({key,entry,depth:query?0:depth})
      }
      if (entry.kind==='directory' && (expanded.has(key) || (query && example))) collect(key, depth+1)
    }
  }
  collect('',0)

  async function select(key:string,entry:LocalEntry,background=false) {
    setNotice('')
    if (entry.kind==='directory') {
      const next = new Set(expanded)
      if (next.has(key)) next.delete(key)
      else {
        next.add(key)
        if (!cache.get(key)?.list) void load(key,entry)
      }
      expand(next)
      return
    }

    if (!root.handle&&reuse(key,background)) return
    const current = ticket.current
    try {
      const blob = await entry.read()
      if(ticket.current!==current)return
      const file=await openFolderFile(repo,root,branch,key,blob)
      if (ticket.current === current) open({blob,file},background)
    } catch (error) {
      if (ticket.current === current) setNotice(fileError(error))
    }
  }

  return <>
    {notice && <p className="directory-note" role="alert">{notice}</p>}
    <div className={'folder-status' + (example ? ' example-status' : '')}>
      {controls}
      {example && <ColumnNames/>}
      <IconButton label="收起全部目录" icon={ChevronsDownUp} disabled={!expanded.size} size={15}
        onClick={()=>expand(new Set())}/>
    </div>
    <div className="directory-tree" aria-label="项目文件树">
      {rows.slice(0,limit).map(({key,entry,message,depth})=>{
        const style = {'--tree-depth':Math.min(depth,10)} as CSSProperties
        if (!entry) return <div className="directory-note" key={key} style={style}>{message}</div>
        const folder = entry.kind==='directory'
        const Folder = expanded.has(key) ? FolderOpen : FolderClosed
        const info = example?.files.get(key)
        return <button key={key} style={style} className="directory-row"
          onContextMenu={e=>menuFor(e,folder ? [
            {label:expanded.has(key)?'收起文件夹':'展开文件夹',icon:Folder,action:()=>void select(key,entry)},
            {label:'复制目录路径',icon:Copy,action:()=>copyText(key)},
          ] : [
            {label:'打开文件',icon:PanelRightOpen,action:()=>void select(key,entry)},
            {label:'在后台打开',icon:FilePlus2,action:()=>void select(key,entry,true)},
            ...pathActions(entry.name,key),
          ])}
          title={key} aria-label={query ? key : entry.name} aria-expanded={folder ? expanded.has(key) : undefined}
          aria-pressed={folder ? undefined : selected===key} onClick={()=>void select(key,entry)}>
          {folder ? <><ChevronRight size={13}/><Folder size={17}/></> :
            <FileIcon size={16} file={{id:key,name:entry.name,size:0,mime:'',origin:'user'}}/>}
          <span className="truncate">{query ? key : entry.name}</span>
          {info && <Metadata meta={{producer:workers.get(workerKey(info.runId,info.workerId)) ?? '项目文件',kind:typeLabel(entry.name),size:info.size}}/>}
        </button>
      })}
    </div>
    {!rows.length && <p className="directory-note">未找到匹配的文件</p>}
    {rows.length>limit && <button className="more-files" onClick={()=>setLimit(limit+120)}>
      显示更多文件
    </button>}
  </>
}

function projectFiles(repo:Repository,store:ConversationStore) {
  const items = new Map<string,{file:FileItem;source:string;group:string;meta:FileMeta}>()
  const workers = new Map<string,string>()
  for (const run of store.records) {
    if (!inProject(run,repo)) continue
    for (const worker of run.workers) workers.set(workerKey(run.id,worker.id),worker.name)
    for (const file of store.filesFor(run.id)) {
      const producer = file.resource==='delivery-files' ? '最终交付' : file.origin==='user' ? '我' : file.origin==='agent' ? 'Agent' : workers.get(workerKey(run.id,file.workerId ?? '')) ?? 'Worker'
      items.set(file.id,{file,source:run.title,group:run.id,meta:{producer,kind:typeLabel(file.name,file),size:file.size}})
    }
  }
  for (const session of store.list) {
    if (session.projectId !== repo.id) continue
    for (const turn of store.inbox[session.id] ?? []) {
      for (const file of turn.attachments ?? []) {
        if (!items.has(file.id)) items.set(file.id,{file,source:session.title,group:session.id,
          meta:{producer:'我',kind:typeLabel(file.name,file),size:file.size}})
      }
    }
  }
  const files = [...items.values()]
  return {
    workers,
    inputs:files.filter(item=>item.file.origin==='user'),
    outputs:files.filter(item=>item.file.origin!=='user'),
  }
}

function FilePanel({repo,store,branch,selected,open,openSession,resetFolder,actions,reuse}:Omit<Props,'active'|'track'> & {
  selected?:Preview;open:OpenPreview;resetFolder:()=>void;actions:FileActions;reuse:Reuse
}) {
  const [tab,setTab] = useState<'folder'|'inputs'|'outputs'>('folder')
  const panel = useRef<HTMLElement>(null)
  useLayoutEffect(()=>{
    if (!selected) return
    const next = requestAnimationFrame(()=>{
      panel.current?.querySelector('.directory-row[aria-pressed=true]')?.scrollIntoView({block:'nearest'})
    })
    return ()=>cancelAnimationFrame(next)
  },[selected])
  const [search,setSearch] = useState('')
  const query = search.trim().toLowerCase()
  const real = isLocalRepository(repo)
  const linked=useSyncExternalStore(subscribeFolders,()=>linkedFolder(repo))
  const folder = useMemo(()=>real ? linked : sampleFolder(repo,branch),[real,linked,repo,branch])
  const treeKey=useMemo(()=>crypto.randomUUID(),[folder])
  const files = useMemo(()=>projectFiles(repo,store),[repo,store.records,store.inbox,store.list])
  const example = useMemo(()=>exampleIndex(repo,branch),[repo,branch])
  const terms = query.split(/\s+/)
  const matches = tab==='folder' ? [] : files[tab].filter(({file,source,meta})=>{
    const text = [file.name,file.path,source,meta.producer,meta.kind].join(' ').toLowerCase()
    return terms.every(term=>text.includes(term))
  })
  const groups = new Map<string, typeof matches>()
  for (const item of matches) {
    if (!groups.has(item.group)) groups.set(item.group,[])
    groups.get(item.group)!.push(item)
  }
  const tabs = [
    {id:'folder',title:'项目目录'},
    {id:'inputs',title:'会话附件',count:files.inputs.length},
    {id:'outputs',title:'工作产物',count:files.outputs.length},
  ] as const
  function reset() {
    resetFolder()
    setSearch('')
  }

  const placeholder = tab==='folder' ? real ? '筛选已展开的文件' : '搜索名称或路径' : '搜索名称、任务或来源'
  return <section ref={panel} className="project-files" aria-label="项目文件">
    <div className="project-file-controls">
      <div role="group" aria-label="文件来源">
        {tabs.map(t=><button key={t.id} aria-pressed={tab===t.id} onClick={()=>{
          if (t.id!==tab) {
            setTab(t.id)
            setSearch('')
            panel.current?.closest('.panel-list')?.scrollTo({top:0})
          }
        }}>
          {t.title}{'count' in t && <small>{t.count}</small>}
        </button>)}
      </div>
      {(folder || tab!=='folder') && <label className="need-search">
        <Search size={16}/><input aria-label="筛选文件" placeholder={placeholder} value={search} onChange={e=>setSearch(e.target.value)}/>
        {search && <IconButton icon={X} size={14} label="清空文件筛选" onClick={()=>setSearch('')}/>}
      </label>}
    </div>

    {tab==='folder' ? <>
      {!folder ? <div className="folder-message">
        <FolderOpen size={29}/><p>重新选择「{repo.path}」即可查看目录。会话记录已保留。</p>
        <FolderPicker store={store} open={openSession} reconnect={repo} connected={reset} text="重新关联文件夹"/>
      </div> : <>
        <FolderTree key={treeKey} root={folder} repo={repo} branch={branch} query={query} example={example} workers={files.workers} selected={selected?.blob ? selected.file.path : undefined}
          open={open} reuse={reuse} controls={<>
          <span className="truncate">{real ? folder.handle ? '浏览器只读' : '浏览器快照' : branch + ' 上的示例文件'}</span>
          <div className="spacer"/>
          {real && <FolderPicker store={store} open={openSession} reconnect={repo} connected={reset} text="重新关联"/>}
          {real && <button onClick={()=>{disconnectFolder(repo);reset()}}>断开</button>}
          {folder.handle && <IconButton label="刷新目录" icon={RefreshCw} size={15} onClick={()=>{connectFolder(repo,folder);reset()}}/>}
        </>}/>
        {real && <p className="directory-note">隐藏目录、依赖和常见私密配置已略过。文件仅在本机按需打开。</p>}
      </>}
    </> : <>
      {!!matches.length && <div className="output-head">
        <span>{query ? '匹配 ' + matches.length + ' 个文件' : '按运行分组'}</span>
        <ColumnNames/>
      </div>}
      {[...groups].map(([key,items],index)=><details key={tab+key+!!query} className="output-files" open={!!query||index===0}>
        <summary onContextMenu={event=>{
          const element=event.currentTarget.parentElement as HTMLDetailsElement
          menuFor(event,[
            {label:element.open?'收起分组':'展开分组',icon:ChevronRight,action:()=>{element.open=!element.open}},
            {label:'筛选这次运行',icon:ListFilter,action:()=>setSearch(items[0].source)},
            {label:'复制分组名称',icon:Copy,action:()=>copyText(items[0].source)},
          ])
        }}>
          <ChevronRight size={13}/><span className="truncate">{items[0].source}</span>
          <small>{items.length}</small>
        </summary>
        {items.map(({file,meta,source})=><button key={file.id} className="directory-row saved-file"
          onContextMenu={event=>menuFor(event,[
            {label:'打开文件',icon:PanelRightOpen,action:()=>open({file,source})},
            {label:'在后台打开',icon:FilePlus2,action:()=>open({file,source},true)},
            ...actions(file),
          ])}
          title={file.path ?? file.name} aria-pressed={file.id===selected?.file.id} onClick={()=>open({file,source})}>
          <FileIcon file={file} size={17}/>
          <span className="truncate">{file.name}</span>
          <Metadata meta={meta}/>
        </button>)}
      </details>)}
      {!matches.length && <div className="folder-message"><FileX2 size={28}/>
        <p>{query?'没有匹配的文件':tab==='inputs'?'会话中还没有发送过附件':'这个项目还没有生成文件'}</p>
      </div>}
    </>}
  </section>
}

export function useProjectFiles({repo,store,branch,active,openSession,track}:Props) {
  const {selected,open,resetFolder,actions,preview,reuse}=useFileTabs({store,branch,active,projectId:repo.id,openSession,track})
  return {
    panel:<FilePanel repo={repo} store={store} openSession={openSession} branch={branch}
      selected={selected} open={open} resetFolder={resetFolder} actions={actions} reuse={reuse}/>,
    preview,
  }
}

