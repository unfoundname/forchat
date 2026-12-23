import { useRef, useState } from 'react'
import { Copy, Download, FileAudio, FileImage, FileText, Paperclip, X } from 'lucide-react'
import { IconButton } from '../../shared/ui'
import { copyText, menuFor } from '../../shared/context'
import { downloadFile, fileSize } from '../../files/files'
import { request } from '../api'
import type { HostFile } from '../types'
import { addFiles, describe, rowsFromServer, type SavedAttachment, type Row } from './attachmentProtocol'
import '../../files/files.css'
import './attachments.css'

export { addFiles, parseAttachments, encodeAttachments, type SavedAttachment } from './attachmentProtocol'

type OpenFile=(file:HostFile)=>void
type PickerProps={files:File[];change:(files:File[])=>void;disabled:boolean;onError?:(message:string)=>void}
const icons={text:FileText,image:FileImage,audio:FileAudio}
const labels={text:'文本',image:'图片',audio:'录音'}

export function AttachmentPicker({files,change,disabled,onError}:PickerProps) {
  const field=useRef<HTMLInputElement>(null)
  const [error,fail]=useState('')
  function choose(incoming:File[]) {
    const notify=onError??fail
    try {
      change(addFiles(files,incoming))
      notify('')
    } catch(e) {notify(e instanceof Error?e.message:'未能添加附件。')}
  }
  return <>
    <input type="file" hidden multiple aria-label="选择附件" disabled={disabled} ref={field}
      onChange={e=>{
        const input=e.currentTarget
        if(input.files?.length)choose(Array.from(input.files))
        input.value=''
      }}/>
    <IconButton label="添加附件" type="button" icon={Paperclip} disabled={disabled} onClick={()=>field.current?.click()}/>
    {error&&<span role="alert" className="attachment-error">{error}</span>}
  </>
}

async function download(row:Row,blob?:Blob) {
  if(!blob) {
    if(!row.url)throw Error('当前消息没有可读取的原件。')
    const response=await request(row.url)
    const media=response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()
    const valid=row.kind==='audio'?media==='audio/webm':/^image\/(png|jpeg|gif|webp)$/.test(media??'')
    if(!valid)throw Error('未能读取原件，请重新打开会话。')
    blob=await response.blob()
  }
  await downloadFile({name:row.name,mime:blob.type,size:blob.size,origin:'user',id:row.id},blob)
}

function Attachments({rows,openFile,remove,disabled}:{
  rows:Row[];openFile?:OpenFile;remove?:(index:number)=>void;disabled?:boolean
}) {
  const [error,fail]=useState('')
  if(!rows.length)return null
  const seen=new Map<string,number>()
  return <div className="file-list host-files" role="group" aria-label={remove?'待发送附件':'附件列表'}>
    {rows.map((row,index)=>{
      const Icon=icons[row.kind]
      const normalized=row.name.toLowerCase()
      const order=(seen.get(normalized)??0)+1
      seen.set(normalized,order)
      const ordinal=rows.some((other,i)=>i!==index&&other.name.toLowerCase()===normalized)?'第 '+order+' 份':''
      const name=row.name+(ordinal?' · '+ordinal:'')
      const available=!!row.url||!!row.file||row.text!==undefined
      function local() {
        return row.file??(row.text===undefined?undefined:new Blob([row.text],{type:'text/plain;charset=utf-8'}))
      }
      function save() {
        fail('')
        void download(row,local()).catch(e=>fail(e instanceof Error&&!(e instanceof TypeError)?e.message:'下载失败，请重试。'))
      }
      function open() {
        if(!openFile)return save()
        fail('')
        openFile({id:row.id,title:row.name,url:row.url,blob:local()})
      }
      return <div className="attachment-row" key={row.id+'-'+index} onContextMenu={e=>menuFor(e,[
        ...openFile?[{label:'预览文件',icon:FileText,action:open,disabled:!available}]:[],
        {label:'复制文件名',icon:Copy,action:()=>copyText(row.name)},
        {label:'下载文件',icon:Download,action:save,disabled:!available},
        ...remove?[{label:'移除附件',icon:X,separator:true,action:()=>remove(index),disabled}]:[],
      ])}>
        <button type="button" className="attachment-open" title={name} disabled={!available}
          aria-label={(openFile?'预览 ':'下载 ')+name} onClick={open}>
          <span className="attachment-mark"><Icon size={18}/></span>
          <span className="attachment-info"><b className="truncate">{row.name}</b>
            <small className="truncate">{[ordinal,labels[row.kind],row.file&&fileSize(row.file.size),!available&&'原件不可用'].filter(Boolean).join(' · ')}</small>
          </span>
        </button>
        {remove?<IconButton label={'移除 '+name} icon={X} size={14} type="button" disabled={disabled} onClick={()=>remove(index)}/>:
          openFile&&<IconButton label={'下载 '+name} icon={Download} size={14} type="button" disabled={!available} onClick={save}/>}
      </div>
    })}
    {error&&<span className="attachment-error" role="alert">{error}</span>}
  </div>
}

export function MessageFiles({files,sid,openFile}:{files:SavedAttachment[];sid:string;openFile?:OpenFile}) {
  return <Attachments rows={rowsFromServer(sid,files)} openFile={openFile}/>
}
export function UploadList({files,change,disabled,openFile}:PickerProps&{openFile?:OpenFile}) {
  const rows=files.map((file):Row=>{
    const metadata=describe(file)
    return {id:'pending-'+metadata.id,file,url:'',name:metadata.name,
      kind:metadata.kind==='image'||metadata.kind==='audio'?metadata.kind:'text'}
  })
  return <Attachments rows={rows} openFile={openFile} disabled={disabled}
    remove={index=>change(files.filter((_,i)=>i!==index))}/>
}
