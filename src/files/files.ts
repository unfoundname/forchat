import type { FolderAnchor } from './folderAnchors'
import {isForChat} from '../forchat/mode'

export type FileKind = 'text' | 'image' | 'audio' | 'video' | 'pdf' | 'file'

export interface FileItem {
  id:string
  name:string
  size:number
  mime:string
  origin:'user' | 'agent' | 'worker'
  resource?:'message'|'brief'|'artifacts'|'delivery-files'|'project'
  messageId?:string
  localOnly?:boolean
  delivery?:number
  kind?:FileKind
  runId?:string
  workerId?:string
  path?:string
  folder?:FolderAnchor
  media_type?:string
  /** Only bundled or generated text is inline. User uploads are stored by id. */
  text?:string
}

const extensions:Record<string,string> = {
  png:'image/png', jpg:'image/jpeg', jpeg:'image/jpeg', gif:'image/gif', webp:'image/webp',
  avif:'image/avif', bmp:'image/bmp', ico:'image/x-icon',
  mp3:'audio/mpeg', m4a:'audio/mp4', aac:'audio/aac', wav:'audio/wav', oga:'audio/ogg',
  ogg:'audio/ogg', opus:'audio/opus', flac:'audio/flac', weba:'audio/webm',
  mp4:'video/mp4', m4v:'video/mp4', webm:'video/webm', ogv:'video/ogg', mov:'video/quicktime',
  pdf:'application/pdf', md:'text/markdown', csv:'text/csv', json:'application/json',
}
const textual = /\.(txt|mdx?|markdown|csv|tsv|log|jsonl?|toml|ya?ml|ini|conf|sql|html?|css|less|s[ac]ss|svg|xml|tsx?|[cm]?jsx?|vue|svelte|py|rs|go|java|kt|rb|php|c|h|cpp|hpp|cs|lua|sh|ps1|bat|diff|patch|tex|r|dart|swift)$/i

export function visibleName(raw:string) {
  const name = raw.split(/[\\/]/).at(-1)?.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g,'').trim()
  return !name || name === '.' || name === '..' ? '未命名附件' : name
}

function mimeFor(name:string, raw:string) {
  const supplied = raw.split(';')[0].trim().toLowerCase()
  if (supplied && supplied !== 'application/octet-stream') return supplied
  const suffix = name.toLowerCase().split('.').at(-1)!
  if (Object.hasOwn(extensions,suffix)) return extensions[suffix]
  return textual.test(name) ? 'text/plain' : 'application/octet-stream'
}

/** Active formats (HTML, JS, XML and SVG) are always shown as escaped source. */
export function fileKind(file:FileItem):FileKind {
  const mime = mimeFor(file.name,file.mime || file.media_type || '')
  if (file.text !== undefined || textual.test(file.name) || mime.startsWith('text/') ||
    /(?:javascript|json|xml|typescript|yaml)$/.test(mime)) return 'text'
  if (/^image\/(png|jpeg|webp|gif|bmp|avif|x-icon|vnd.microsoft.icon)$/.test(mime)) return 'image'
  if (/^audio\/(mpeg|mp3|wav|x-wav|ogg|aac|webm|opus|flac|mp4|x-m4a)$/.test(mime)) return 'audio'
  if (/^video\/(mp4|ogg|webm|quicktime|x-m4v)$/.test(mime)) return 'video'
  if (mime === 'application/pdf') return 'pdf'
  return 'file'
}

export function fileSize(bytes:number) {
  const units = ['B','KB','MB','GB','TB']
  let index = 0
  while (bytes >= 1024 && index < units.length - 1) { bytes /= 1024; index++ }
  return Number(bytes.toFixed(index && bytes < 10 ? 1 : 0)) + ' ' + units[index]
}

function id() {
  return 'a-' + Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')
}

export function fileItem(file:File, options:Partial<FileItem> = {}):FileItem {
  const name = visibleName(options.name || file.name)
  const mime = mimeFor(name,options.mime || options.media_type || file.type)
  const item:FileItem = {id:options.id ?? id(),name,size:file.size,mime,origin:options.origin ?? 'user',
    runId:options.runId,workerId:options.workerId,path:options.path,resource:options.resource,folder:options.folder}
  item.kind = fileKind(item)
  if (['image','audio','video'].includes(item.kind)) item.media_type = mime
  return item
}

export function textFile(name:string, text:string, options:Partial<FileItem> = {}):FileItem {
  return {...options, id:options.id ?? id(), name:visibleName(name), origin:options.origin ?? 'agent',
    size:new Blob([text]).size, mime:options.mime || 'text/plain', kind:'text', text}
}

const content = 'content'
let connection:Promise<IDBDatabase> | undefined
function database() {
  if((typeof __FORCHAT_HOST__!=='undefined'&&__FORCHAT_HOST__)||isForChat())
    throw Error('工作台附件由 ForChat 服务管理。')
  if (connection) return connection
  connection = new Promise<IDBDatabase>((resolve,reject)=>{
    const request = indexedDB.open('workbench.attachments',1)
    request.onupgradeneeded = () => request.result.createObjectStore(content)
    request.onerror = () => reject(request.error)
    request.onblocked = () => reject(new Error('附件存储正被其他窗口占用，请稍后再试。'))
    request.onsuccess = () => {
      const db = request.result
      db.onversionchange = () => { db.close(); connection = undefined }
      db.onclose = () => { connection = undefined }
      resolve(db)
    }
  }).catch((error:unknown) => {
    connection = undefined
    if (error instanceof DOMException) throw new Error('浏览器无法打开本地附件存储，请检查站点存储权限。')
    throw error
  })
  return connection
}

async function transact<T>(mode:IDBTransactionMode, start:(store:IDBObjectStore) => () => T) {
  const db = await database()
  return new Promise<T>((resolve,reject)=>{
    const tx = db.transaction(content,mode)
    tx.onabort = () => reject(tx.error)
    try {
      const end = start(tx.objectStore(content))
      tx.oncomplete = () => resolve(end())
    } catch(error) {
      tx.abort()
      reject(error)
    }
  })
}

/** Commit a whole selection together. Callers only receive references after the write succeeds. */
export async function importFiles(files:File[]):Promise<FileItem[]> {
  if (!files.length) return []
  const items = files.map(file=>fileItem(file))
  try {
    return await transact('readwrite', store=>{
      files.forEach((file,i)=>store.add(file.slice(0,file.size,items[i].mime),items[i].id))
      return () => items
    })
  } catch(error) {
    if (error instanceof Error && error.name === 'QuotaExceededError') {
      throw new Error('浏览器存储空间不足，未添加附件。请释放空间或选择较小的文件。')
    }
    if (error instanceof Error && error.message.startsWith('浏览器')) throw error
    throw new Error('未能在本机保存附件。请确认文件可读且浏览器允许本地存储。')
  }
}

export async function discardFile(item:FileItem) {
  if (item.origin !== 'user' || item.text !== undefined) return
  await transact('readwrite',store=>{
    store.delete(item.id)
    return () => undefined
  })
}

// Directory content must never fall through to the attachment database, even
// when a tab survives the selection that originally supplied the file.
export const folderReaders=new WeakMap<FileItem,()=>File|undefined>()
export async function fileBlob(file:FileItem, direct?:Blob):Promise<Blob> {
  const mime = mimeFor(file.name,file.mime || file.media_type || '')
  if(file.folder) {
    const bound=folderReaders.get(file)?.()
    if(!bound)throw new Error('项目目录关联已失效。')
    return bound.slice(0,bound.size,mime)
  }
  if (direct) return direct.slice(0,direct.size,mime)
  if (file.text !== undefined) return new Blob([file.text],{type:'text/plain;charset=utf-8'})
  const source = await transact('readonly',store=>{
    const data = store.get(file.id)
    return () => data.result as Blob | undefined
  })
  if (!source) throw new Error('本机未找到附件内容，可能已清除浏览器数据。')
  return source.slice(0,source.size,mime)
}

export async function downloadFile(file:FileItem, direct?:Blob) {
  const data = await fileBlob(file,direct)
  // A download always uses an inert content type, including for code and HTML.
  const url = URL.createObjectURL(data.slice(0,data.size,'application/octet-stream'))
  const link = document.createElement('a')
  link.href = url
  link.download = visibleName(file.name)
  document.body.append(link)
  try { link.click() } finally {
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url),30000)
  }
}

