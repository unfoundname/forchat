import {useCallback,useEffect,useRef,useState,type SetStateAction} from 'react'
import {ApiError,errorText,get,post,request,segment} from '../api'
import type {ChatProps,Raw} from '../types'
import {encodeAttachments,parseAttachments} from './attachmentProtocol'
import type {Base} from './taskProtocol'

type Draft={text:string;files:File[];citation?:ChatProps['citation'];base?:Base}
const empty:Draft={text:'',files:[]}
type ResponseDraft=Raw&{text?:string;defer?:boolean;discussion?:boolean;version:number;base?:Base;citation?:Draft['citation']}

async function restore(sid:string,url:string,signal:AbortSignal) {
  const raw=await get<ResponseDraft>(url,signal)
  if(!Number.isSafeInteger(raw.version)||raw.version<0)throw Error('无法核对服务端草稿版本。')
  const files=await Promise.all(parseAttachments(raw.attachments).map(async item=>{
    if(item.kind==='text')return new File([item.text??''],item.name,{type:'text/plain'})
    const blob=await (await request('/sessions/'+segment(sid)+'/attachments/'+segment(item.id),{signal})).blob()
    return new File([blob],item.name,{type:blob.type})
  }))
  return {version:raw.version,legacy:raw.defer===true||raw.discussion===true,
    draft:{text:raw.text??'',files,citation:raw.citation,base:raw.base}}
}

// A draft has exactly one durable copy, in the session service. Local state
// buffers edits until the service acknowledges a compare-and-swap write.
export function useServerDraft(props:ChatProps) {
  const {session,project,active}=props
  const enabled=project.capabilities?.sessionDrafts===true&&!session.archived&&!project.archived
  const agent=enabled&&project.capabilities?.submitDraft===true&&project.capabilities?.sessionAgent===true
  const url='/sessions/'+segment(session.id)+'/draft'
  const [draft,setDraft]=useState(empty)
  const [ready,loaded]=useState(!enabled)
  const [error,warn]=useState('')
  const [reload,readAgain]=useState(0)
  const seq=useRef(0), current=useRef<Draft>(empty), saved=useRef<Draft>(empty)
  const writing=useRef<Promise<void>|undefined>(undefined)
  const blocked=useRef(false)
  const requestId=useRef('')
  const legacy=useRef<Draft|undefined>(undefined)
  const [conflict,conflicted]=useState(false)
  const timer=useRef<number|undefined>(undefined)
  const edit=useCallback((change:SetStateAction<Draft>)=>{
    const next=typeof change==='function'?change(current.current):change
    current.current=next
    requestId.current=''
    setDraft(next)
  },[])
  const remoteVersion=session.raw.draftVersion
  useEffect(()=>{
    if(!enabled){loaded(true);return}
    if(!active||blocked.current||writing.current||current.current!==saved.current)return
    if(ready&&(typeof remoteVersion!=='number'||remoteVersion<=seq.current))return
    const read=new AbortController()
    const start=seq.current
    void restore(session.id,url,read.signal).then(response=>{
      if(read.signal.aborted||seq.current!==start||current.current!==saved.current)return
      seq.current=response.version
      current.current=saved.current=response.draft
      legacy.current=response.legacy?response.draft:undefined
      setDraft(response.draft)
      loaded(true)
      warn('')
    }).catch(e=>{if(!read.signal.aborted)warn(errorText(e))})
    return ()=>read.abort()
  },[active,enabled,session.id,ready,remoteVersion,reload,url])

  const flush=useCallback(async()=>{
    window.clearTimeout(timer.current)
    if(!enabled)return
    if(!ready||blocked.current)throw Error('请先核对服务端草稿。')
    if(writing.current)return writing.current
    if(current.current===saved.current)return
    const write=async()=>{
      while(current.current!==saved.current){
        const snapshot=current.current
        const {files,...body}=snapshot
        const attachments=files===saved.current.files?undefined:await encodeAttachments(files)
        const result=await post<ResponseDraft>(url,{...body,...(agent?{}:{defer:false,discussion:false}),version:seq.current,attachments})
        if(result.version!==seq.current+1)throw Error('服务端未确认草稿版本。')
        seq.current=result.version
        legacy.current=undefined
        saved.current=snapshot
        warn('')
      }
    }
    writing.current=write().catch(e=>{
      if(e instanceof ApiError&&e.status===409){blocked.current=true;conflicted(true)}
      warn(errorText(e))
      throw e
    }).finally(()=>{writing.current=undefined})
    return writing.current
  },[url,enabled,ready,agent])

  useEffect(()=>{
    if(!ready||!enabled||blocked.current||draft===saved.current)return
    const save=()=>{void flush().catch(()=>{})}
    timer.current=window.setTimeout(save,250)
    window.addEventListener('pagehide',save)
    return ()=>{window.clearTimeout(timer.current);window.removeEventListener('pagehide',save)}
  },[draft,ready,enabled,flush])
  useEffect(()=>()=>{if(ready&&enabled)void flush().catch(()=>{})},[ready,enabled,flush])
  async function submission(){
    if(!enabled)return
    // An untouched older draft may still have a non-default send mode on the server.
    // Normalize it only on explicit submission, using the same versioned save as an edit.
    if(current.current===legacy.current)edit({...current.current})
    await flush()
    requestId.current ||= crypto.randomUUID()
    return {draftVersion:seq.current,requestId:requestId.current}
  }
  function submitted(){
    if(enabled)seq.current++
    requestId.current=''
    const next=enabled?empty:{...empty,base:current.current.base}
    current.current=saved.current=next
    setDraft(next)
    warn('')
  }
  function restoreServer(){
    if(!enabled){
      current.current=saved.current=empty
      setDraft(empty)
      return
    }
    current.current=saved.current
    blocked.current=false
    conflicted(false)
    loaded(false)
    readAgain(n=>n+1)
  }
  return {draft,edit,ready,agent,submission,submitted,error,conflict,restoreServer,
    retry:()=>ready?void flush().catch(()=>{}):restoreServer()}
}
