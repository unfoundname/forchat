import type { Repository } from '../data/repositories'

// Directory handles and File objects never enter the saved project record.
type NativeDirectory = FileSystemDirectoryHandle & {
  values?: () => AsyncIterable<FileSystemHandle>
  entries?: () => AsyncIterable<[string,FileSystemHandle]>
  queryPermission?: (options:{mode:'read'}) => Promise<PermissionState>
}
type BrowserWithPicker = Window & {
  showDirectoryPicker?:(options:{mode:'read'}) => Promise<NativeDirectory>
}

export type LocalEntry =
  | { kind:'file'; name:string; read:()=>Promise<File> }
  | { kind:'directory'; name:string; list:()=>Promise<LocalEntry[]> }
export type SelectedFolder = {
  name: string
  list: () => Promise<LocalEntry[]>
  handle?: NativeDirectory
}

const activeFolders = new Map<string,SelectedFolder>()
const observers = new Set<()=>void>()
export function subscribeFolders(notify:()=>void) {
  observers.add(notify)
  return () => { observers.delete(notify) }
}
export const isLocalRepository = (repo:Repository) => repo.id.startsWith('local-')
export const linkedFolder = (repo:Pick<Repository,'id'>) => activeFolders.get(repo.id)
export function disconnectFolder(repo:Repository) {
  activeFolders.delete(repo.id)
  observers.forEach(notify=>notify())
}
export function connectFolder(repo:Repository, folder:SelectedFolder) {
  // A fresh binding retires every preview from the previous association,
  // even on a refresh of the same native directory handle.
  activeFolders.set(repo.id,{...folder})
  observers.forEach(notify=>notify())
}
export function localRepository(folder:SelectedFolder, repositories:Repository[]):Repository {
  const labels = new Set(repositories.map(repo => repo.project.toLowerCase()))
  let project = folder.name
  for (let n=2; labels.has(project.toLowerCase()); n++) project = folder.name + ' (' + n + ')'
  return {
    id:'local-' + crypto.randomUUID(), project, path:folder.name, branches:[],
    summary:'本地文件夹，按需只读预览。',
  }
}

export function supportedPicker() {
  return typeof (window as BrowserWithPicker).showDirectoryPicker === 'function'
}

const ignored = new Set(['node_modules','__pycache__','venv','coverage','dist','build','target',
  '$recycle.bin','system volume information','thumbs.db','desktop.ini','id_rsa','id_ed25519','id_ecdsa',
  'credentials','credentials.json','auth.json','local.settings.json','kubeconfig','service-account.json'])
// Apply the same exclusions to native handles and browser snapshot selections.
function allowed(name:string) {
  return name && !name.startsWith('.') && !ignored.has(name.toLowerCase())
    && !/[/\\\x00-\x1F]/.test(name)
    && !/(^|[_.-])(env|secrets?|passwords?|tokens?|credentials?|private[-_]key|service[-_]account)([_.-]|$)/i.test(name)
    && !/\.local\.(js|json|toml|ini|config|ya?ml)$/i.test(name)
    && !/\.(key|pem|crt|p12|pfx|jks|keystore|cer|kdbx|ovpn|gpg|ppk|asc)$/i.test(name)
}

function checkRoot(name:string) {
  if (!allowed(name)) throw new Error('请选择普通项目文件夹。隐藏目录、私密配置和依赖目录不会载入。')
}

async function children(directory:NativeDirectory) {
  const result:LocalEntry[] = []
  function add(entry:FileSystemHandle) {
    if (!allowed(entry.name)) return
    if (entry.kind === 'directory') {
      result.push({kind:'directory',name:entry.name,list:()=>children(entry as NativeDirectory)})
    } else {
      result.push({kind:'file',name:entry.name,read:()=>(entry as FileSystemFileHandle).getFile()})
    }
  }
  if (directory.values) {
    for await (const entry of directory.values()) add(entry)
  } else if (directory.entries) {
    for await (const [,entry] of directory.entries()) add(entry)
  } else {
    throw new Error('浏览器无法列出目录。请改用兼容方式重新选择。')
  }
  return result
}

export async function chooseNativeFolder():Promise<SelectedFolder> {
  const handle = await (window as BrowserWithPicker).showDirectoryPicker!({mode:'read'})
  checkRoot(handle.name)
  if (handle.queryPermission && await handle.queryPermission({mode:'read'}) !== 'granted') {
    throw new DOMException('Read permission required', 'NotAllowedError')
  }
  return {handle,name:handle.name,list:()=>children(handle)}
}

// webkitdirectory exposes the file list in one pass. Index only its relative path
// metadata here. No file bytes are requested until the user opens a leaf.
export function snapshotFolder(files:FileList):SelectedFolder {
  const root = files.item(0)?.webkitRelativePath.split('/')[0]
  if (!root) throw new Error('浏览器未返回文件夹。若是空目录，请使用支持直接选择文件夹的浏览器。')
  checkRoot(root)
  return listedFolder(root,files, file=>file.webkitRelativePath, file=>file)
}

function listedFolder<T>(root:string,entries:Iterable<T>,pathOf:(value:T)=>string,read:(value:T)=>File) {
  const index = new Map<string,Map<string,LocalEntry>>()
  index.set('',new Map())
  const list = async (dir:string) => Array.from(index.get(dir)!.values())
  for (const entry of entries) {
    const [name,...parts] = pathOf(entry).split('/')
    if (name !== root || !parts.length || parts.some(part=>!allowed(part))) continue
    let parent = ''
    for (const part of parts.slice(0,-1)) {
      const path = parent + '/' + part
      if (!index.has(path)) {
        index.set(path,new Map())
        index.get(parent)!.set(part,{kind:'directory',name:part,list:()=>list(path)})
      }
      parent = path
    }
    const leaf = parts.at(-1)!
    index.get(parent)!.set(leaf,{kind:'file',name:leaf,read:async()=>read(entry)})
  }
  return {name:root,list:()=>list('')}
}

// The seed projects contain patches rather than real repositories. Reconstruct
// the last known contents for the chosen branch and its inherited main history.
export function sampleFolder(repo:Repository, branchName:string):SelectedFolder {
  const branch = repo.branches.find(item=>item.name===branchName)
  const main = repo.branches.find(item=>item.name==='main')
  const base = main?.commits.findIndex(c=>c.hash===branch?.base) ?? -1
  const inherited = base >= 0 ? main!.commits.slice(base) : []
  const commits = [...(branch?.commits ?? []), ...inherited].reverse()
  const contents = new Map<string,string>()
  for (const patch of [...commits.flatMap(c=>c.files), ...branch?.changes ?? []]) {
    if (patch.after) contents.set(patch.path,patch.after)
    else contents.delete(patch.path)
  }
  return listedFolder(repo.project,contents,([path])=>repo.project+'/'+path,
    ([path,text])=>new File([text],path.split('/').at(-1)!,{type:'text/plain'}))
}

// A display name narrows candidates. Only a handle comparison can establish
// identity. An unavailable handle (after reload or compatibility mode) always
// needs an explicit association, never an automatic replacement by name.
export async function identifyFolder(folder:SelectedFolder,repositories:Repository[]) {
  const ambiguous:Repository[] = []
  for (const repo of repositories) {
    if (!isLocalRepository(repo)) continue
    const previous = linkedFolder(repo)
    if (previous===folder) return {existing:repo, ambiguous:[]}
    if (previous?.handle && folder.handle) {
      try {
        if (previous.handle === folder.handle || await previous.handle.isSameEntry(folder.handle)) return {existing:repo, ambiguous:[]}
        continue
      } catch { /* A stale handle does not prove whether this is the same folder. */ }
    }
    if (repo.path === folder.name) ambiguous.push(repo)
  }
  return {existing:undefined,ambiguous}
}

export function fileError(reason:unknown) {
  const name = (reason as {name?:string})?.name
  if (name === 'SecurityError' || name === 'NotAllowedError') return '无法访问文件夹。请允许浏览器读取，或改用兼容方式选择。'
  if (name === 'NotFoundError' || name === 'NotReadableError') return '文件可能已移动或删除。请刷新目录，或重新关联文件夹。'
  return reason instanceof Error && name === 'Error' ? reason.message : '暂时无法读取，请重新选择文件夹。'
}

