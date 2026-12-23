import { useEffect, useRef, useState } from 'react'
import { Copy, Download, FileText, FileCode2, Image, LoaderCircle } from 'lucide-react'
import { copyText, menuFor } from '../../shared/context'
import { IconButton } from '../../shared/ui'
import { downloadFile, fileSize } from '../../files/files'
import { request } from '../api'
import type { DeliveryProps,HostFile } from '../types'
import { resourceBlob,resourceFile,type Resource } from './resource'
import './resource.css'

type Props={item:Resource;openFile:DeliveryProps['openFile'];caption?:string;displayName?:string}

export function ResourceRow({item,openFile,...labels}:Props) {
  // A new pin or attachment revision must never inherit the last row's state.
  const file=resourceFile(item)
  return <FileAction key={file.id} file={file} item={item} openFile={openFile} {...labels}/>
}

function FileAction({file,item,openFile,caption,displayName}:Props & {file:HostFile}) {
  const Icon=/\.(png|jpe?g|gif|webp)$/i.test(item.name)?Image:
    /\.(?:[cm]?[jt]sx?|py|css|html|json)$/i.test(item.name)?FileCode2:FileText
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const pending=useRef<AbortController|null>(null)
  useEffect(()=>()=>pending.current?.abort(),[])
  const view=()=>openFile(file)
  async function save(){
    if(pending.current)return
    const ctrl=new AbortController()
    pending.current=ctrl
    setBusy(true)
    setError('')
    try {
      const response=await request(item.url,{signal:ctrl.signal,redirect:'error',cache:'no-store'})
      const blob=await resourceBlob(item,response)
      if(ctrl.signal.aborted)return
      await downloadFile({name:item.name,id:file.id,origin:'worker',size:blob.size,mime:'application/octet-stream'},blob)
    } catch(error) {
      if(ctrl.signal.aborted)return
      const status=error&&typeof error==='object'&&'status' in error?error.status:undefined
      if(status===409)setError('文件版本已变化，请等交付记录更新后重新核对。')
      else if(status===404)setError('此文件已不可用，请核对当前交付记录。')
      else setError(error instanceof Error?error.message:'下载失败，请重试。')
    } finally {
      pending.current=null
      if(!ctrl.signal.aborted)setBusy(false)
    }
  }
  return <div className="host-resource-row" onContextMenu={e=>menuFor(e,[
    {label:'预览文件',icon:FileText,action:view},
    {label:'下载文件',icon:Download,disabled:busy,action:save},
    {label:'复制文件路径',icon:Copy,action:()=>copyText(item.path)},
    ...(item.sha256?[{label:'复制 SHA-256',icon:Copy,action:()=>copyText(item.sha256!)}]:[]),
  ])}>
    <button type="button" className="host-resource-open" aria-label={'预览 '+item.name} title={item.path} onClick={view}>
      <Icon size={16}/>
      <span className="host-resource-name">
        <span className="truncate">{displayName||item.name}</span>
        {caption!=null?caption&&<small className="host-resource-path truncate">{caption}</small>:
          item.path!==item.name&&<small className="host-resource-path truncate">{item.path}</small>}
      </span>
      {item.size!=null&&<small className="host-resource-size">{fileSize(item.size)}</small>}
    </button>
    <IconButton type="button" label={busy?'正在下载 '+item.name:'下载 '+item.name} icon={busy?LoaderCircle:Download}
      size={15} disabled={busy} onClick={save}/>
    {error&&<p role="alert">{error}</p>}
  </div>
}
