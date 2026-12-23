import {Activity,ChevronsUpDown,FileCode2,FolderOpen,GitBranch,GitFork,Globe2,SquareTerminal} from 'lucide-react'
import {IconButton,Menu} from '../../shared/ui'
import type {WorkerSpace} from './workspace'
import './worktree.css'

const tools=[
  ['terminal','终端',SquareTerminal],['editor','代码编辑器',FileCode2],
  ['git','Git 管理',GitBranch],['browser','浏览器',Globe2],['processes','后台进程',Activity],
] as const
export type DevelopmentTool=typeof tools[number][0]
export function isTool(value:string):value is DevelopmentTool{return tools.some(([key])=>key===value)}
const state=(w:WorkerSpace)=>!w.current?'已换轮':w.control==='operator'?'接管中':w.control==='requested'?'交接中':
  w.control==='finished'?'已结束':w.kind==='shared'?'共享目录':w.kind==='snapshot'?'项目快照':'独立工作树'

export function WorktreeBar({rows,active,selected,change,open,dirty}:{
  rows:WorkerSpace[];active:string;selected?:string;dirty:Set<string>
  change:(id?:string)=>void;open:(tool:DevelopmentTool)=>void
}){
  const current=rows.find(w=>w.id===selected)
  const ordered=[...rows].reverse().sort((a,b)=>Number(a.control==='finished')-Number(b.control==='finished'))
  const title=current?.name??(selected?'工作树已失效':'项目目录')
  return <div className="fc-desk-scope" aria-label="开发工作区" data-scope={selected??'project'}>
    <Menu label="切换工作区" className="mod-button fc-tree-select" align="left"
      filterLabel={rows.length>6?'查找 Worker 或运行':undefined}
      choices={[{key:'project',label:(dirty.has('')?'• ':'')+'项目目录',selected:!selected,icon:FolderOpen,action:()=>change()},
        ...ordered.map(w=>({key:w.id,label:(dirty.has(w.id)?'• ':'')+w.name+' · '+state(w)+' · '+w.run.slice(-6)+' / '+w.delivery,
          selected:w.id===selected,action:()=>change(w.id)}))]}>
      {selected?<GitFork size={15}/>:<FolderOpen size={15}/>}
      <span className="truncate" title={title}>{title}</span><ChevronsUpDown size={14}/>
    </Menu>
    {current&&<small title={current.run+' · 第 '+current.delivery+' 轮 · '+current.directory} data-held={current.control==='operator'}>
      {state(current)}</small>}
    <div className="spacer"/>
    <div className="fc-desk-tools" role="group" aria-label="开发工具">
      {tools.map(([id,label,icon])=><IconButton key={id} icon={icon} size={16} aria-pressed={active===id}
        label={'切到'+label} onClick={()=>open(id)}/>)}
    </div>
  </div>
}
