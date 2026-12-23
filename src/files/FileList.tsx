import { useEffect, useState } from 'react'
import { Copy, Download, File, FileArchive, FileAudio, FileBraces, FileCode2, FileImage,
  FileSpreadsheet, FileText, FileVideo, X } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { copyText, menuFor } from '../shared/context'
import { downloadFile, fileBlob, fileKind, fileSize, type FileItem } from './files'
import './files.css'

const icons = {file:File,image:FileImage,audio:FileAudio,video:FileVideo,pdf:FileText,text:FileText}

export function FileIcon({file,size=20}:{file:FileItem;size?:number}) {
  const icon = fileKind(file)
  const Icon = /\.(csv|xlsx?|ods)$/i.test(file.name) ? FileSpreadsheet :
    /\.(zip|7z|tar|gz|rar|bz2)$/i.test(file.name) ? FileArchive :
    /\.(jsonl?|toml|yaml|yml)$/i.test(file.name) ? FileBraces :
    /\.(tsx?|[cm]?jsx?|css|html?|svg|vue|py|rs|go|java|cpp|php|sql)$/i.test(file.name) ? FileCode2 : icons[icon]
  return <Icon size={size} aria-hidden="true"/>
}

function Thumbnail({file}:{file:FileItem}) {
  const [src,setSrc] = useState('')
  useEffect(()=>{
    let disposed = false
    let url = ''
    fileBlob(file).then(blob=>{
      if (disposed) return
      url = URL.createObjectURL(blob)
      setSrc(url)
    }).catch(()=>setSrc(''))
    return () => { disposed=true; if (url) URL.revokeObjectURL(url) }
  },[file.id])
  return src ? <img alt="" src={src} loading="lazy" decoding="async" onError={()=>setSrc('')}/> : <FileIcon file={file}/>
}

interface Props {
  files:FileItem[]
  open:(file:FileItem)=>void
  remove?:(file:FileItem)=>void
}

export function FileList({files,open,remove}:Props) {
  const [error,setError] = useState('')
  if (!files.length) return null
  const counts=new Map<string,number>()
  const ordinals=new Map<string,number>()
  for(const file of files) {
    const key=file.name.toLowerCase()
    const ordinal=(counts.get(key)??0)+1
    counts.set(key,ordinal)
    ordinals.set(file.id,ordinal)
  }
  return <div className="file-list" role="group" aria-label={remove?'待发送附件':'附件列表'}>
    {files.map(file=>{
      const duplicate=(counts.get(file.name.toLowerCase())??1)>1
      const ordinal=duplicate?'第 '+ordinals.get(file.id)+' 份':''
      const label=duplicate?file.name+' · '+ordinal:file.name
      return <div className="attachment-row" key={file.id} data-entry-key={'file/'+file.id} onContextMenu={e=>menuFor(e,[
      {label:'预览文件',icon:File,action:()=>open(file)},
      {label:'复制文件名',icon:Copy,action:()=>void copyText(file.name)},
      ...(file.path?[{label:'复制文件路径',icon:Copy,action:()=>void copyText(file.path!)}]:[]),
      {label:'下载文件',icon:Download,action:()=>void downloadFile(file).catch(()=>setError('本机未找到文件，请重新添加。'))},
      ...(remove?[{label:'移除附件',icon:X,separator:true,action:()=>remove(file)}]:[]),
    ])}>
      <button type="button" className="attachment-open" aria-label={'预览 '+label}
        title={file.path||label} onClick={()=>{setError('');open(file)}}>
        <span className="attachment-mark">
          {fileKind(file)==='image' ? <Thumbnail file={file}/> : <FileIcon file={file}/>}
        </span>
        <span className="attachment-info">
          <b className="truncate">{file.name}</b>
          <small className="truncate">{ordinal&&ordinal+' · '}{file.resource==='brief'?'Agent · ':''}{fileSize(file.size)}{file.localOnly?' · 仅预览':''}</small>
        </span>
      </button>
      {remove ?
        <IconButton type="button" label={'移除 '+label} icon={X} size={15} onClick={()=>remove(file)}/> :
        <IconButton type="button" label={'下载 '+label} icon={Download} size={15} onClick={async()=>{
          setError('')
          try { await downloadFile(file) }
          catch { setError('无法读取「'+file.name+'」，请确认附件仍保存在本机。') }
        }}/>}
    </div>})}
    {error && <p className="attachment-error" role="alert">{error}</p>}
  </div>
}

