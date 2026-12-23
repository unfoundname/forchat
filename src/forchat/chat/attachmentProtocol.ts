import { fileItem, visibleName, type FileItem } from '../../files/files'
import { classifyForChat, mapDirectAttachments } from '../../files/protocol'
import { segment } from '../api'

export type SavedAttachment={id:string;kind:'text'|'image'|'audio';name:string;text?:string}

export function parseAttachments(value:unknown):SavedAttachment[] {
  if(value==null)return []
  if(!Array.isArray(value))throw Error('服务端返回的附件列表无效。')
  const seen=new Set<string>()
  return value.map(file=>{
    if(!file||typeof file.id!=='string'||!/^[a-z0-9_-]+$/i.test(file.id)||seen.has(file.id)||
      typeof file.name!=='string'||!file.name.trim()||
      file.kind!=='text'&&file.kind!=='image'&&file.kind!=='audio')throw Error('服务端返回的附件标识或类型无效。')
    seen.add(file.id)
    // Keep server identity. Never follow a URL supplied as part of a message.
    return {id:file.id,kind:file.kind,name:visibleName(file.name),
      ...(file.kind==='text'&&typeof file.text==='string'?{text:file.text}:{})}
  })
}

// A picked file stays in memory until the composer releases it. In particular,
// do not persist uploads or look up server attachments in the demo database.
const picked=new WeakMap<File,FileItem>()
export function describe(file:File) {
  let entry=picked.get(file)
  if(!entry) {
    entry=fileItem(file)
    picked.set(file,entry)
  }
  return entry
}

export function addFiles(current:File[],incoming:File[]):File[] {
  const next=[...current,...incoming]
  if(next.length>10)throw Error('一条消息最多可添加 10 个附件。')
  const unsupported=classifyForChat(next.map(describe)).previewOnly[0]
  if(unsupported)throw Error('无法发送「'+unsupported.name+'」。请选择文本、PNG、JPEG、WebP、GIF 或 WebM/Opus 录音。')
  return next
}

export async function encodeAttachments(files:File[]) {
  return mapDirectAttachments(files.map(blob=>({file:describe(blob),blob})))
}

export type Row={id:string;name:string;kind:SavedAttachment['kind'];url:string;file?:File;text?:string}
export function rowsFromServer(sid:string,files:SavedAttachment[]):Row[] {
  return files.map(f=>({...f,id:'attachment-'+sid+'-'+f.id,url:f.kind==='text'
    ?'':'/sessions/'+segment(sid)+'/attachments/'+segment(f.id)}))
}
