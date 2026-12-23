import {useEffect,useRef,useState,type ClipboardEvent,type DragEvent} from 'react'
import { FileUp, Paperclip } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { discardFile,fileBlob,importFiles,type FileItem } from '../files/files'
import { FileList as AttachmentList } from '../files/FileList'
import { validateForChat,supportsHandoff } from '../files/protocol'
import { usePreference, isAttachmentInUse } from '../shared/preferences'

const limit=10

export function useAttachments(sessionId:string) {
  const field=useRef<HTMLInputElement>(null)
  const [files,setFiles]=usePreference<FileItem[]>('attachments.'+sessionId,[])
  const [loading,busy]=useState(false)
  const [error,fail]=useState('')
  const [drag,setDrag]=useState(false)
  const live=useRef(true)
  const working=useRef(false)
  useEffect(()=>{
    live.current=true
    const end=()=>setDrag(false)
    window.addEventListener('dragend',end)
    return ()=>{live.current=false;window.removeEventListener('dragend',end)}
  },[])

  async function add(list:FileList) {
    const incoming=Array.from(list)
    if(!incoming.length || working.current) return
    fail('')
    if(incoming.length+files.length>limit) {fail('每条消息最多可附加 10 个文件。请减少数量或分次发送。');return}
    busy(true);working.current=true
    try {
      const saved=await importFiles(incoming)
      try {
        await validateForChat([...files,...saved])
        if(live.current) setFiles(items=>[...items,...saved.map(file=>({
          ...file,resource:'message' as const,localOnly:!supportsHandoff(file),
        }))])
        else await Promise.all(saved.map(discardFile))
      } catch (e) {
        await Promise.allSettled(saved.map(discardFile))
        throw e
      }
    } catch(err) {
      if(live.current)fail(err instanceof Error?err.message:'没有添加文件，请重试。')
    } finally {
      working.current=false
      if(live.current)busy(false)
    }
  }
  function remove(item:FileItem) {
    if(working.current)return
    setFiles(items=>items.filter(it=>it.id!==item.id))
    fail('')
    // Another window may already have sent this same draft.
    try {
      if(localStorage.getItem('workbench.v1.feedback')?.includes(item.id)||isAttachmentInUse(item.id))return
    } catch { return }
    void discardFile(item).catch(()=>fail('已从草稿移除，暂时无法清除本地副本。'))
  }
  async function submit(action:()=>void,citation?:FileItem) {
    if(working.current)return
    if(!files.length&&!citation)return action()
    working.current=true
    busy(true)
    try {
      const {previewOnly}=await validateForChat(citation?[citation,...files]:files)
      await Promise.all(previewOnly.map(file=>fileBlob(file)))
      if(live.current)action()
    } catch(error) {
      if(live.current)fail(error instanceof Error ? error.message : '附件无法读取，请重新添加。')
    } finally {
      working.current=false
      if(live.current)busy(false)
    }
  }
  function clear() {setFiles([]);fail('')}
  const handlers={
    onDragOver(e:DragEvent) {
      if(e.dataTransfer.types.includes('Files')) { e.preventDefault();e.dataTransfer.dropEffect='copy'; setDrag(true) }
    },
    onDragLeave(e:DragEvent) {
      if(!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget))setDrag(false)
    },
    onDrop(e:DragEvent) {
      if(!e.dataTransfer.types.includes('Files'))return
      e.preventDefault();setDrag(false);void add(e.dataTransfer.files)
    },
    onPaste(e:ClipboardEvent) {
      if(!e.clipboardData.files.length)return
      e.preventDefault();void add(e.clipboardData.files)
    },
  }
  const pick=<>
    <input type="file" ref={field} aria-label="选择附件" hidden multiple onChange={e=>{
      if(e.target.files?.length)void add(e.target.files)
      e.target.value=''
    }}/>
    <IconButton icon={Paperclip} label="添加附件" size={17} disabled={loading} onClick={()=>field.current?.click()}/>
  </>
  const hint=drag && <div className="drop-message"><FileUp size={26}/>松开以添加到当前会话</div>
  return {files,loading,error,handlers,pick,hint,clear,fail,remove,submit}
}

export function DraftFiles({input,open,hide}:{input:ReturnType<typeof useAttachments>;open:(f:FileItem)=>void;hide:(f:FileItem)=>void}) {
  return <>
    {input.loading && <p role="status" className="attachment-error">正在检查附件…</p>}
    {input.error && <p role="alert" className="attachment-error">{input.error}</p>}
    {input.files.some(f=>f.localOnly)&&<p className="attachment-error">标有“仅预览”的文件保留在本机会话中，不会下发给 Worker。</p>}
    <AttachmentList files={input.files} open={open} remove={f=>{hide(f);input.remove(f)}}/>
  </>
}

