import {ChevronRight,Copy,FileText,FolderClosed,GitBranch,Search,FilePlus2,FilePenLine,FolderPlus} from 'lucide-react'
import {useLayoutEffect,useState} from 'react'
import {Dialog,IconButton} from '../../shared/ui'
import {errorText,post} from '../api'
import {workspaceURL,authority,type WorkerSpace} from '../development/workspace'
import {copyText,menuFor} from '../../shared/context'
import {fileSize} from '../../files/files'
import type {HostFile,HostProject} from '../types'
import {directory,repositoryFile,repositoryPath} from './repositoryPaths'
import {useRecordSync} from './useRecordSync'

export function Repository({project,space,active,openFile,initialPath,edit,editing=false,revision=0}:{
  space?:WorkerSpace; edit?:(path:string)=>void;editing?:boolean;revision?:number
  project:HostProject;active:boolean;openFile:(item:HostFile)=>void;initialPath?:string[]
}) {
  const [parts,setPath]=useState<string[]>(initialPath??[])
  const [query,search]=useState('')
  const [adding,add]=useState<'create'|'mkdir'>()
  const [entry,rename]=useState('')
  const [warning,warn]=useState('')
  const [saving,busy]=useState(false)
  const [sequence,bump]=useState(0)
  useLayoutEffect(()=>{if(initialPath)go(initialPath)},[initialPath])
  const path=repositoryPath(project.id,parts,space)
  const state=useRecordSync({active:active&&project.sourceBound,path,parse:directory,waitMs:edit?4000:15000,refreshKey:revision+'-'+sequence})
  if(!project.sourceBound)return <div className="fc-empty" role="status">请从侧栏项目菜单关联文件夹。</div>
  const entries=state.value?.entries.filter(e=>e.name.toLowerCase().includes(query.toLowerCase().trim()))??[]
  function go(next:string[]){setPath(next);search('')}
  function create(action:'create'|'mkdir'){add(action);warn('');rename('')}
  async function submit(){
    if(saving||!entry.trim()||!adding)return
    const leaf=entry.trim()
    if(/[\\/]/.test(leaf)){warn('请在当前目录输入一个名称。');return}
    busy(true);warn('')
    try{
      const result=await post<{path:string}>(workspaceURL(project.id,space)+'document',{...authority(space),action:adding,path:[...parts,leaf].join('/')})
      add(undefined);bump(s=>s+1);search('')
      if(adding==='create')edit?.(result.path)
      else go([...parts,leaf])
    }catch(e){warn(errorText(e))}finally{busy(false)}
  }
  return <section className="fc-repository" aria-label="项目文件">
    {edit&&<div className="dev-toolbar dev-files-tools">
      <h2>{editing?'选择要编辑的文件':'项目文件'}</h2><span className="spacer"/>
      <button className="mod-button" disabled={!!space&&!space.canWrite} onClick={()=>create('create')}><FilePlus2 size={15}/>新建文件</button>
      <IconButton label="新建文件夹" icon={FolderPlus} size={16} disabled={!!space&&!space.canWrite} onClick={()=>create('mkdir')}/>
    </div>}
    <nav aria-label="文件路径">{[project.name,...parts].map((name,i)=><button key={i} onClick={()=>go(parts.slice(0,i))}>
      {i>0&&<ChevronRight size={13}/>}<span className="truncate">{name}</span></button>)}</nav>
    <label data-no-context><Search size={15}/><input aria-label="搜索当前目录" value={query}
      onChange={e=>search(e.target.value)} placeholder="搜索当前目录"/>
      {state.value?.branch&&<><GitBranch size={14}/><span className="truncate">{state.value.branch}</span></>}</label>
    {state.error&&<p role="alert">{state.error} <button onClick={state.retry}>重试</button></p>}
    <div key={path} className="fc-dir" data-scroll>
      {entries.map(entry=>{
        const child=[...parts,entry.name],name=child.join('/')
        const folder=entry.kind==='directory'
        const Icon=folder?FolderClosed:FileText
        function open() {
          if(folder)go(child)
          else if(editing&&edit)edit(name)
          else openFile(repositoryFile(project.id,parts,entry,space))
        }
        return <div key={name} className="dev-dir-row"><button title={name} aria-label={entry.name} onClick={open} onContextMenu={e=>menuFor(e,[
          {label:folder?'打开目录':'预览文件',icon:Icon,action:folder?open:()=>openFile(repositoryFile(project.id,parts,entry,space))},
          ...(!folder&&edit?[{label:'编辑文件',icon:FilePenLine,action:()=>edit(name)}]:[]),
          {label:'复制相对路径',icon:Copy,action:()=>copyText(name)},
        ])}><Icon size={15}/><span className="truncate">{entry.name}</span>
          {!folder&&typeof entry.size==='number'&&<small>{fileSize(entry.size)}</small>}</button>
          {!folder&&edit&&<IconButton label={'编辑 '+name} icon={FilePenLine} size={15} onClick={()=>edit(name)}/>}
        </div>
      })}
      {!entries.length&&!state.error&&<p role="status">{state.loading?'正在读取目录…':query?'没有匹配的文件':'目录为空'}</p>}
    </div>
    {adding&&<Dialog className="dev-dialog" label={adding==='create'?'新建文件':'新建文件夹'} dismiss={()=>add(undefined)}>
      <form onSubmit={e=>{e.preventDefault();void submit()}}>
        <small>{[project.name,...parts].join(' / ')}</small>
        <label>{adding==='create'?'文件名':'文件夹名'}<input required value={entry} onChange={e=>rename(e.target.value)}
          placeholder={adding==='create'?'main.ts':'src'} autoComplete="off" spellCheck={false}/></label>
        {warning&&<p role="alert">{warning}</p>}
        <footer><button className="mod-button" type="button" onClick={()=>add(undefined)}>取消</button>
          <button className="mod-button primary" disabled={!entry.trim()||saving}>创建</button></footer>
      </form>
    </Dialog>}
  </section>
}
