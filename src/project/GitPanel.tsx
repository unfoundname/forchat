import { useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import {
  ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, CircleCheck, Copy, Files,
  FileCode2, FileText, FolderClosed, FolderOpen, FolderTree, GitBranch, GitCommitHorizontal,
  List, ListTree, Network, Search, Undo2, X,
} from 'lucide-react'
import type { Branch, Commit, Patch } from '../data/repositories'
import type { Worker } from '../data/runs'
import type { Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import { IconButton, Menu } from '../shared/ui'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import { Branches } from './Branches'
import { compareFile, directory, fileName, fileStatus, totals } from './changes'
import { Counts } from './Diff'
import { CommitDialog } from './CommitDialog'
import { workerKey, type Group, type RepositoryState } from './useRepository'
import './git.css'

type Props = {
  monitor:Monitor
  store:ConversationStore
  git:RepositoryState
  onRequirement:(runId:string, workerId:string) => void
}

const modes = [
  { id:'folders', label:'目录', icon:FolderTree },
  { id:'tasks', label:'需求', icon:ListTree },
  { id:'list', label:'列表', icon:List },
] as const
type ItemProps = {
  workers:Map<string,Worker>
  selected?:Patch
  open:(patch:Patch)=>void
  onRequirement:Props['onRequirement']
}

function FileEntry({patch,selected,workers,open,onRequirement}:ItemProps & {patch:Patch}) {
  const worker = workers.get(workerKey(patch.runId,patch.workerId))
  const Type = patch.path.endsWith('.md') ? FileText : FileCode2
  function actions():ContextAction[] {
    const options:ContextAction[] = [
      {label:'查看文件差异',icon:Type,action:()=>open(patch)},
    ]
    if (worker) options.push({label:'定位来源需求',icon:ListTree,action:()=>onRequirement(patch.runId,worker.id)})
    return [...options,
      {label:'复制文件路径',icon:Copy,separator:true,action:()=>copyText(patch.path)},
      {label:'复制文件名',icon:FileText,action:()=>copyText(fileName(patch.path))},
    ]
  }
  return <div className="patch-entry" data-selected={selected === patch} onContextMenu={event=>menuFor(event,actions())}>
    <button className="file-row" aria-pressed={selected === patch} title={patch.path} onClick={() => open(patch)}>
      <Type size={16}/>
      <span className="file-name"><b className="truncate">{fileName(patch.path)}</b>
        <small className="truncate">{directory(patch.path)}</small></span>
      <span className="by-worker truncate">{worker?.name}</span>
      <span className="file-kind">{fileStatus(patch)}</span>
      <Counts {...compareFile(patch)}/><ChevronRight size={14}/>
    </button>
    {worker && <button className="patch-origin" aria-label={'定位需求 ' + worker.task}
      title={'定位需求 ' + worker.task + '（' + worker.name + '）'}
      onClick={() => onRequirement(patch.runId,worker.id)}>
      <ListTree size={15}/><span className="truncate">{worker.task}</span>
    </button>}
  </div>
}

function FileTree({git,fold,...props}:ItemProps & {git:RepositoryState; fold:boolean}) {
  const {root,groups,mode} = git
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set())
  useLayoutEffect(() => {
    setCollapsed(fold ? new Set(groups.keys()) : new Set())
  },[fold,groups])
  // Reveal a file reached with the diff's next/previous controls or a deep link.
  useLayoutEffect(() => {
    if (!props.selected) return
    const selected = props.selected
    const ancestors = new Set<string>()
    if (mode === 'folders') {
      let prefix = ''
      for (const part of selected.path.split('/').slice(0,-1)) {
        prefix += '/' + part
        ancestors.add(prefix)
      }
    } else if (mode === 'tasks') {
      let id:string | undefined = selected.workerId
      while (id) {
        const key = workerKey(selected.runId,id)
        ancestors.add(key)
        id = props.workers.get(key)?.parent
      }
    }
    setCollapsed(old => new Set([...old].filter(key => !ancestors.has(key))))
  }, [props.selected,mode,props.workers])

  function toggle(id:string) {
    setCollapsed(old => {
      const result = new Set(old)
      if (result.has(id)) result.delete(id)
      else result.add(id)
      return result
    })
  }
  function render(item:Group,depth:number):ReactNode {
    const closed = collapsed.has(item.id)
    const origin = item.origin
    const FolderIcon = mode === 'tasks' ? Network : closed ? FolderClosed : FolderOpen
    return <div className="change-group" key={item.id}
      style={{'--indent-level':Math.min(depth,6)} as CSSProperties}>
      {item.id && <div className="change-title" onContextMenu={event=>menuFor(event,[
        {label:closed?'展开分组':'折叠分组',icon:closed?ChevronRight:ChevronDown,action:()=>toggle(item.id)},
        ...(origin ? [{label:'定位来源需求',icon:ListTree,action:()=>props.onRequirement(origin.runId,origin.workerId)}] : []),
        {label:origin?'复制需求名称':'复制目录路径',icon:Copy,separator:true,action:()=>copyText(origin?item.title:item.id.slice(1))},
      ])}>
        <button className="change-folder" aria-expanded={!closed}
          title={mode === 'folders' ? item.id.slice(1) : item.title} onClick={() => toggle(item.id)}>
          {closed ? <ChevronRight size={14}/> : <ChevronDown size={14}/>}
          <FolderIcon size={15}/><span className="truncate">{item.title}</span><small>{item.count}</small>
        </button>
        {origin && <IconButton label={'打开需求分组 ' + item.title} size={15} icon={ListTree}
          onClick={() => props.onRequirement(origin.runId,origin.workerId)}/>}
      </div>}
      {!closed && <>
        {item.entries.map(patch => <FileEntry key={patch.path} patch={patch} {...props}/>)}
        {[...item.children.values()].map(child => render(child,depth+1))}
      </>}
    </div>
  }
  return <div className={'files group-' + mode}>{render(root,0)}</div>
}

export function GitPanel({monitor,store,git,onRequirement}:Props) {
  const view = monitor.workspace!
  const {repo,branch,pane,commit,file,query,setQuery,normalized,changes,commits} = git
  const workers = useMemo(() => new Map(store.records.flatMap(run => run.workers.map(w =>
    [workerKey(run.id,w.id),w] as const))),[store.records])
  const [committing,setCommitting] = useState(false)
  const section = useRef<HTMLElement>(null)
  const [folded,setFolded] = useState(false)
  const [searching,setSearching] = useState(false)
  const [fold,setFold] = useState(false)
  const {mode} = git
  const showFiles = pane === 'changes'
  const resultCount = showFiles ? changes.length : commits.length

  useLayoutEffect(() => {
    if (!file) return
    const frame = requestAnimationFrame(() => {
      section.current?.querySelector<HTMLElement>('.file-row[aria-pressed=true]')
        ?.scrollIntoView({block:'nearest',inline:'nearest'})
    })
    return () => cancelAnimationFrame(frame)
  },[commit?.hash,file?.path,mode,branch.name])

  function stopSearch() {
    setSearching(false)
    setQuery('')
  }
  function chooseBranch(b:Branch,c?:Commit) {
    stopSearch()
    setFold(false)
    monitor.browse({...view, branch:b.name, pane:c ? 'commits' : undefined, commit:c?.hash,file:c?.files[0].path})
  }
  function switchTab(tab:'changes'|'commits') {
    stopSearch()
    setFold(false)
    monitor.browse({...view, pane:tab, commit:undefined, file:undefined})
  }
  function setMode(mode:RepositoryState['mode']) {
    git.setMode(mode)
    setFold(false)
  }
  function openCommit(item:Commit) {
    const first = item.files.find(f => git.matchesPatch(f,item)) ?? item.files[0]
    monitor.browse({...view, pane:'commits',commit:item.hash,file:first.path})
  }
  const fileProps:ItemProps = {
    workers,selected:file,onRequirement,
    open:patch => monitor.browse({...view,file:patch.path}),
  }
  const groupsAvailable = showFiles && branch.changes.length > 0
  return <section className="git-panel git-browser" aria-label="Git 变更" ref={section}>
    <div className="git-head">
      <button className="toggle-map" aria-expanded={!folded} onClick={() => setFolded(!folded)}>
        Git 分支<small>{repo.branches.length}</small><ChevronDown size={14}/>
      </button>
      <span className="git-scope">示例仓库</span>
      <div className="spacer"/>
      <Menu className="branch-options" label="切换查看的分支" choices={repo.branches.map(item => ({
        label:item.name,selected:branch === item,icon:GitBranch,action:()=>chooseBranch(item),
      }))}>
        <GitBranch size={15}/><span className="truncate">{branch.name}</span><ChevronDown size={14}/>
      </Menu>
    </div>
    {!folded && <Branches repo={repo} active={branch} choose={chooseBranch} selected={commit}/>}
    <div className="git-toolbar">
      <div className="work-tabs" role="group" aria-label="Git 记录类型">
        <button aria-pressed={showFiles} onClick={() => switchTab('changes')}>变更文件<small>{branch.changes.length}</small></button>
        <button aria-pressed={!showFiles} onClick={() => switchTab('commits')}>提交记录<small>{branch.commits.length}</small></button>
      </div>
      <div className="spacer"/>
      {groupsAvailable && <div className="file-grouping">
        <div className="mode-options" role="group" aria-label="按不同方式查看变更">
          {modes.map(({id,label,icon:Icon}) => <button key={id} aria-pressed={mode === id} aria-label={'按'+label+'查看'}
            title={'按'+label+'查看'} onClick={() => setMode(id)}><Icon size={15}/><span>{label}</span></button>)}
        </div>
        <Menu className="icon-button compact-mode" label="文件显示方式"
          choices={modes.map(({id,label,icon}) => ({label,icon,selected:mode === id,action:()=>setMode(id)}))}>
          {mode === 'folders' ? <FolderTree size={16}/> : mode === 'tasks' ? <ListTree size={16}/> : <List size={16}/>}
        </Menu>
        {mode !== 'list' && <IconButton label={fold ? '展开全部分组' : '收起全部分组'}
          icon={fold ? ChevronsUpDown : ChevronsDownUp} size={15} onClick={() => setFold(!fold)}/>}
      </div>}
      <div className={'git-search' + (searching || query ? ' searching' : '')}>
        {searching || query ? <>
          <Search size={15}/>
          <input autoFocus type="text" placeholder={showFiles ? '文件、需求或 Worker' : '提交、哈希、文件或需求'}
            value={query} onChange={e => {setQuery(e.target.value);setFold(false)}} aria-label="筛选 Git 记录"
            onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); stopSearch() } }}/>
          {normalized && <small>{resultCount} 条</small>}
          <IconButton label="关闭筛选" icon={X} size={15} onClick={stopSearch}/>
        </> : <>
          {groupsAvailable && <Counts {...totals(branch.changes)}/>}
          {groupsAvailable && <button className="prepare" onClick={() => setCommitting(true)}>
            <GitCommitHorizontal size={17}/>提交
          </button>}
          {git.canUndo && <button className="prepare" onClick={() => {
            git.undo()
            switchTab('changes')
          }}><Undo2 size={15}/>撤回模拟提交</button>}
          <IconButton label="筛选 Git 记录" icon={Search} size={16} onClick={() => setSearching(true)}/>
        </>}
      </div>
    </div>
    {committing && <CommitDialog branch={branch} close={() => setCommitting(false)}
      save={(title,paths) => {
        const hash = git.save(title,paths)
        setCommitting(false)
        monitor.browse({...view,pane:'commits',commit:hash,file:paths[0]})
      }}/>}
    {showFiles ?
      <FileTree {...fileProps} git={git} fold={fold}/> :
      <div className="commits">
        {commits.map(item => {
          const current = commit === item
          return <div key={item.hash} className="commit-entry">
            <button className="commit-row" aria-pressed={current} aria-expanded={current}
              onContextMenu={event=>menuFor(event,[
                {label:current?'收起提交文件':'查看提交文件', icon:current?ChevronDown:GitCommitHorizontal,
                  action:()=>current ? monitor.browse({...view,pane:'commits',commit:undefined,file:undefined}) : openCommit(item)},
                {label:'复制提交哈希',icon:Copy,separator:true,action:()=>copyText(item.hash)},
                {label:'复制提交说明',icon:FileText,action:()=>copyText(item.title)},
                {label:'复制变更文件列表',icon:Files,action:()=>copyText(item.files.map(f=>f.path).join('\n'))},
              ])}
              onClick={() => current ? monitor.browse({...view,pane:'commits',commit:undefined,file:undefined}) : openCommit(item)}
              title={item.title}>
              <GitCommitHorizontal size={18}/><span className="truncate">{item.title}</span>
              <span className="commit-size">{item.files.length} 个文件</span>
              <span className="commit-hash">{item.hash}</span>
              <time>{item.time}</time>{current ? <ChevronDown size={15}/> : <ChevronRight size={15}/>}
            </button>
            {current && <div className="commit-files">
              {item.files.map(patch => <FileEntry key={patch.path} patch={patch} {...fileProps}/>)}
            </div>}
          </div>
        })}
      </div>}
    {resultCount === 0 && <div className="git-empty">
      {normalized ? <>没有匹配的记录<button onClick={stopSearch}>清除筛选</button></> :
        <><CircleCheck size={16}/>这个分支没有未提交的变更<button onClick={() => switchTab('commits')}>查看提交记录</button></>}
    </div>}
  </section>
}

