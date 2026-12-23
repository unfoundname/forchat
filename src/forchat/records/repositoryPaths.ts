import {workspaceURL,type WorkerSpace} from '../development/workspace'
import {get,segment} from '../api'
import type {FilePosition} from '../../files/fileAnchors'
import type {HostFile,HostProject,Raw} from '../types'

type Entry={name:string;kind:'file'|'directory';modified?:number;size?:number}
export function directory(value:unknown) {
  const raw=value as Raw
  if(!Array.isArray(raw?.entries))throw Error('服务端没有返回目录列表。')
  const entries:Entry[]=raw.entries.filter(e=>e&&(e.kind==='file'||e.kind==='directory')&&
    typeof e.name==='string'&&e.name&&e.name!=='.'&&e.name!=='..'&&!/[\\/\x00-\x1f]/.test(e.name))
  const head=raw.head as Raw|undefined
  return {entries,branch:typeof head?.branch==='string'?head.branch:undefined}
}

export function repositoryPath(id:string,parts:string[],space?:WorkerSpace) {
  const base=space?workspaceURL(id,space):'/projects/'+segment(id)+'/'
  return base+'repository'+(parts.length?'?path='+encodeURIComponent(parts.join('/')):'')
}

export function repositoryFile(id:string,parts:string[],entry:Entry,space?:WorkerSpace):HostFile {
  const name=[...parts,entry.name].join('/')
  return {id:JSON.stringify(['repository',name,entry.modified,entry.size,space?.id]),title:entry.name,
    url:repositoryPath(id,[],space)+'-file?path='+encodeURIComponent(name)}
}

// Treat links as references, never as file-system access. Resolve them against
// the same server listing as the file browser, including the server's exclusions.
export type ProjectReference={path:string;position?:FilePosition}
export function projectReference(value:string):ProjectReference|undefined {
  let path=value.replaceAll('\\','/').replace(/^file:\/\/\/(?=[a-z]:\/)/i,'')
  if(/^\/[a-z]:\//i.test(path))path=path.slice(1)
  const point=/(?::(\d+)(?::(\d+))?|#L(\d+)(?:-L?(\d+))?)$/i.exec(path)
  const position=point?{line:Number(point[1]??point[3]),
    column:point[2]?Number(point[2]):undefined,endLine:point[4]?Number(point[4]):undefined}:undefined
  path=path.slice(0,point?.index).replace(/^\.\//,'')
  const drive=/^[a-z]:\//i.test(path)
  const body=drive?path.slice(3):path.replace(/^\//,'')
  if(!body||path.startsWith('//')||/[<>:"|?*\x00-\x1f\x7f]/.test(body))return
  const parts=body.replace(/\/$/,'').split('/')
  if(parts.some(p=>!p||/[. ]$/.test(p)||/^(?:\.git|\.worktrees)$/i.test(p)))return
  return {path:path.replace(/\/$/,''),position}
}

export async function sourceFolder(project:HostProject,signal:AbortSignal,space?:WorkerSpace) {
  const data=await get(space?workspaceURL(project.id,space)+'source':'/projects/'+segment(project.id)+'/source',signal)
  if(typeof data.source!=='string'||!data.source)throw Error('找不到当前项目目录。')
  return data.source
}

export async function findReference(project:HostProject,path:string,signal:AbortSignal,space?:WorkerSpace) {
  if(!project.sourceBound)throw Error('这个项目还没有关联工作目录。')
  let name=path
  const absolute=/^(?:[a-z]:)?\//i.test(name)
  if(absolute) {
    const root=(await sourceFolder(project,signal,space)).replaceAll('\\','/').replace(/\/$/,'')
    const windows=/^[a-z]:/i.test(root)
    const fold=(v:string)=>windows?v.toLowerCase():v
    if(fold(name)===fold(root))return {directory:[] as string[]}
    if(!fold(name).startsWith(fold(root)+'/'))throw Error('路径在当前项目目录之外。')
    name=name.slice(root.length+1)
  }
  const parts=name.split('/')
  const leaf=parts.pop()!
  const {entries}=directory(await get(repositoryPath(project.id,parts,space),signal))
  const entry=entries.find(e=>e.name===leaf)??entries.find(e=>e.name.toLowerCase()===leaf.toLowerCase())
  if(!entry)throw Error('项目文件中还没有「'+leaf+'」，请核对路径或查看交付证据。')
  if(entry.kind==='directory')return {directory:[...parts,entry.name]}
  return {file:repositoryFile(project.id,parts,entry,space)}
}
