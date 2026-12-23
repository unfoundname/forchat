import type { Repository } from '../data/repositories'
import { fileError, isLocalRepository, linkedFolder, sampleFolder, subscribeFolders, type LocalEntry, type SelectedFolder } from '../project/local'
import { fileItem, folderReaders, type FileItem } from './files'

export type FolderAnchor={projectId:string;branch?:string;path:string;size:number;digest:string}
type Binding={files:WeakMap<FileItem,File>;latest:Map<string,{id:string;hash:string;size:number}>}
const bindings=new WeakMap<SelectedFolder,Binding>()
const watchers=new Set<()=>void>()
const renamed=new WeakMap<FileItem,string>()
export const previousFolderPath=(file:FileItem)=>renamed.get(file)
export function subscribeFolderFiles(listener:()=>void) {
  watchers.add(listener)
  const stop=subscribeFolders(listener)
  return ()=>{stop();watchers.delete(listener)}
}
function retire(root:SelectedFolder,path:string) {
  const binding=bindings.get(root)
  if(!binding?.latest.delete(path))return
  watchers.forEach(notify=>notify())
}
function activeBlob(item:FileItem) {
  const {projectId,path}=item.folder!
  const live=linkedFolder({id:projectId})
  const current=live&&bindings.get(live)
  return current?.latest.get(path)?.id===item.id?current.files.get(item):undefined
}
const changed='项目目录关联已更改，请重新定位引用。'
const unavailable='请先在此项目的文件页重新关联原文件夹，再定位引用。'

// Keep the memory overhead of a full fingerprint bounded for large media.
// Above 8 MiB the digest covers every ordered block digest, plus a size check.
async function digest(blob:Blob) {
  const block=8*1024*1024
  const hash=(bytes:ArrayBuffer)=>crypto.subtle.digest('SHA-256',bytes)
  const hex=(bytes:ArrayBuffer)=>Array.from(new Uint8Array(bytes),n=>n.toString(16).padStart(2,'0')).join('')
  if(blob.size<=block)return hex(await hash(await blob.arrayBuffer()))
  const hashes=new Uint8Array(Math.ceil(blob.size/block)*32)
  for(let i=0;i<blob.size;i+=block){
    hashes.set(new Uint8Array(await hash(await blob.slice(i,i+block).arrayBuffer())),i/block*32)
  }
  return hex(await hash(hashes.buffer))
}

function assertCurrent(repo:Repository,root:SelectedFolder) {
  if(isLocalRepository(repo)&&linkedFolder(repo)!==root)throw Error(changed)
}

export function isFolderFileCurrent(file:FileItem) {
  return !file.folder||!!folderReaders.get(file)?.()
}

// Old reference metadata can outlive a directory permission. Its bytes and
// handles live only under the active binding, never in the saved quote.
export async function openFolderFile(repo:Repository,root:SelectedFolder,branch:string|undefined,
  path:string,blob:File,knownDigest?:string) {
  assertCurrent(repo,root)
  const local=isLocalRepository(repo)
  const folder:FolderAnchor={projectId:repo.id,branch:local?undefined:branch,path,size:blob.size,digest:knownDigest??await digest(blob)}
  assertCurrent(repo,root)
  if(!local) {
    const id='folder-'+await digest(new Blob([JSON.stringify(folder)]))
    const item=fileItem(blob,{id,resource:'project',path,folder})
    folderReaders.set(item,()=>blob)
    return item
  }
  if(!bindings.has(root))bindings.set(root,{files:new WeakMap(),latest:new Map()})
  const binding=bindings.get(root)!
  const previous=binding.latest.get(path)
  if(previous&&previous.hash!==folder.digest)retire(root,path)
  const id=binding.latest.get(path)?.id??'folder-'+crypto.randomUUID()
  const item=fileItem(blob,{id,resource:'project',path,folder})
  binding.latest.set(path,{id,hash:folder.digest,size:blob.size})
  binding.files.set(item,blob)
  folderReaders.set(item,()=>activeBlob(item))
  return item
}

type Leaf=Extract<LocalEntry,{kind:'file'}>
async function atPath(root:SelectedFolder,path:string,check:()=>void) {
  let dir=root
  const parts=path.split('/')
  for(const part of parts.slice(0,-1)) {
    check()
    const nested=(await dir.list()).find(entry=>entry.name===part)
    if(nested?.kind!=='directory')return
    dir=nested
  }
  check()
  const target=(await dir.list()).find(entry=>entry.name===parts.at(-1))
  if(target?.kind==='file')return target
}

export async function resolveFolderFile(repo:Repository|undefined,anchor:FolderAnchor):Promise<FileItem> {
  if(!repo||repo.id!==anchor.projectId)throw Error('该引用属于其他项目，无法从当前目录打开。')
  if(typeof anchor.path!=='string'||anchor.path.split('/').some(p=>!p||p.startsWith('.')||p.includes('\\'))||
    !Number.isSafeInteger(anchor.size)||anchor.size<0||!/^([a-f\d]{64})$/.test(anchor.digest))throw Error('原文件信息不完整，请重新引用。')
  const local=isLocalRepository(repo)
  if(!local&&!repo.branches.some(branch=>branch.name===anchor.branch))throw Error('原分支已不可用，请重新引用。')
  const current=local?linkedFolder(repo):sampleFolder(repo,anchor.branch!)
  if(!current)throw Error(unavailable)
  const root=current
  const check=()=>assertCurrent(repo,root)
  const limit='无法完整核对改名文件，请在项目目录中重新选择并引用。'
  let remaining=2000
  let budget=Math.max(64*1024*1024,anchor.size)
  async function match(entry:Leaf,search=false) {
    check()
    const blob=await entry.read()
    check()
    const latest=bindings.get(root)?.latest.get(anchor.path)
    if(!search&&latest&&latest.size!==blob.size)retire(root,anchor.path)
    if(blob.size!==anchor.size)return
    if(search&&(budget-=blob.size)<0)throw Error(limit)
    const hash=await digest(blob)
    check()
    if(!search&&latest&&latest.hash!==hash)retire(root,anchor.path)
    if(hash===anchor.digest)return blob
  }
  try {
    const direct=await atPath(root,anchor.path,check)
    check()
    if(!direct)retire(root,anchor.path)
    const original=direct&&await match(direct)
    if(original)return openFolderFile(repo,root,anchor.branch,anchor.path,original,anchor.digest)

    // Only an explicit locate action with a missing/changed path can start
    // rename recovery. A partial listing is never evidence of uniqueness.
    let found:{path:string;blob:File}|undefined
    const pending=[{dir:root,prefix:''}]
    while(pending.length) {
      check()
      const {dir,prefix}=pending.pop()!
      for(const entry of await dir.list()) {
        if(--remaining<0)throw Error(limit)
        const path=prefix+entry.name
        if(entry.kind==='directory'){pending.push({dir:entry,prefix:path+'/'});continue}
        if(path===anchor.path)continue
        const blob=await match(entry,true)
        if(!blob)continue
        if(found)throw Error('目录中有多个内容相同的文件，无法确认原文件。请重新引用。')
        found={path,blob}
      }
    }
    check()
    if(!found)throw Error(direct?'原路径的文件内容已更改，未打开新内容。请重新核对并引用。':'当前目录中找不到原文件，请检查目录关联或重新引用。')
    const item=await openFolderFile(repo,root,anchor.branch,found.path,found.blob,anchor.digest)
    renamed.set(item,anchor.path)
    return item
  } catch(error) {
    check()
    throw Error(fileError(error))
  }
}
