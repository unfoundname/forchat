import { visibleName } from '../../files/files'
import type {HostFile,Raw} from '../types'
import {records,string} from './versions'

export type Resource={name:string;path:string;url:string;sha256?:string;size?:number}

export function resourceFile(item:Resource):HostFile {
  return {id:JSON.stringify([item.url,item.sha256,item.size]),title:item.name,url:item.url,sha256:item.sha256}
}

export function deliveryFiles(runId:string,delivery:Raw) {
  const report=delivery.report_file&&delivery.report_sha256
    ?deliveryResource(runId,string(delivery.report_file),string(delivery.report_sha256)):undefined
  const files=records(delivery.files).filter(f=>!report||f.location!==report.path).map(item=>({
    item,resource:deliveryResource(runId,string(item.location),item.sha256==null?undefined:string(item.sha256)),
  }))
  return {report,files}
}

const identity=(value:string)=>typeof value==='string'&&/^[a-z0-9][a-z0-9_-]*$/i.test(value)
const validDigest=(value?:string)=>value==null||typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value)

// Server locations are raw paths, not pre-encoded URLs. Validate segments
// before encoding once so literal percent signs, # and ? remain file names.
function encodedPath(path:string) {
  if(typeof path!=='string'||/[:\\\u0000-\u001f\u007f]/u.test(path))return
  const parts=path.split('/')
  if(parts.some(part=>!part||part==='.'||part==='..'))return
  try {return parts.map(part=>encodeURIComponent(part)).join('/')}
  catch {return} // Invalid UTF-16 from external metadata.
}

export function deliveryResource(runId:string,location:string,sha256?:string):Resource|undefined {
  const encoded=encodedPath(location)
  if(!encoded||!identity(runId)||!validDigest(sha256))return
  if(!/^(?:artifacts|workspace)\//.test(location)&&!/^report(?:-[a-f0-9]{64})?\.md$/.test(location))return
  const pin=sha256?.toLowerCase()
  const url='/runs/'+runId+'/delivery-files/'+encoded+(pin?'?sha256='+pin:'')
  return {url,path:location,name:visibleName(location),sha256:pin}
}

export function attachmentResource(runId:string,path:string,size?:number):Resource|undefined {
  const encoded=encodedPath(path)
  if(!encoded||!identity(runId))return
  return {url:'/runs/'+runId+'/artifacts/'+encoded,path,name:visibleName(path),
    size:size!==undefined&&Number.isSafeInteger(size)&&size>=0?size:undefined}
}

export function versionResource(projectId:string,version:string,
  artifact:{name:string;path:string;sha256?:string;url:string}):Resource|undefined {
  if(!identity(projectId)||!identity(version)||!artifact||typeof artifact.url!=='string'||
    typeof artifact.name!=='string'||!encodedPath(artifact.path)||!validDigest(artifact.sha256))return
  // Preserve the server's index (unavailable artifacts can leave gaps).
  const prefix='/projects/'+projectId+'/versions/'+version+'/artifacts/'
  if(!artifact.url.startsWith(prefix)||!/^\d{1,2}$/.test(artifact.url.slice(prefix.length)))return
  return {name:visibleName(artifact.name||artifact.path),url:artifact.url,
    path:artifact.path,sha256:artifact.sha256?.toLowerCase()}
}

// Keep verified content in memory only. Do not offer mismatched bytes as a download.
export async function resourceBlob(item:Resource,response:Response) {
  if(response.status===409)throw Error('文件版本已变化，请等交付记录更新后重新核对。')
  if(!response.ok||response.redirected)throw Error('无法下载文件，请稍后重试。')
  const body=await response.blob()
  if(item.sha256){
    if(!crypto.subtle)throw Error('当前环境无法核对文件摘要，请用桌面客户端或安全连接重试。')
    const bytes=await crypto.subtle.digest('SHA-256',await body.arrayBuffer())
    const digest=Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('')
    if(digest!==item.sha256)throw Error('文件摘要与原版本不符，下载已取消。')
  }
  return body
}
