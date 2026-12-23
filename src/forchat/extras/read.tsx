import {useEffect,useRef,useState} from 'react'
import {ApiError,get} from '../api'
import {useAutoRefresh} from '../useAutoRefresh'
import type {Raw} from '../types'

// These readers intentionally never pass an opaque service response, manifest,
// plugin settings or arbitrary error text into the page.
export function record(value:unknown):Raw {
  if(!value||typeof value!=='object'||Array.isArray(value))throw Error()
  return value as Raw
}

export function records(value:unknown) {
  if(!Array.isArray(value))throw Error()
  return value.map(record)
}

const credential=/-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}|\b(?:bearer|basic)\s+\S+|(?:authorization|cookie|passw(?:or)?d|token|secret|api[_ -]?key|private[_ -]?key|密码|验证码|授权码|密钥)["']?\s*(?:[:=：]|是)\s*\S+|\beyJ[\w-]{10,}\.[\w-]+\.[\w-]+/i
export function caption(value:unknown) {
  if(typeof value!=='string')return ''
  return credential.test(value)?'敏感内容已隐藏':value
}

export function when(value:unknown) {
  if(typeof value!=='number'||value<=0||!Number.isFinite(value))return ''
  const date=new Date(value*1000)
  if(!Number.isFinite(date.getTime()))return ''
  return date.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})
}

export function useRead<T>(path:string|null,parse:(data:Raw)=>T,serial=0,pollMs=20_000):{result?:T;error?:string} {
  const [state,set]=useState<{path:string;serial:number;result?:T;error?:string}>()
  const reload=useRef<()=>Promise<void>>(undefined)
  useEffect(()=>{
    if(!path)return
    const address=path
    const controller=new AbortController()
    const {signal}=controller
    let pending:Promise<void>|undefined
    async function load() {
      if(signal.aborted||document.hidden)return
      try {
        const data=await get(address,signal)
        if(signal.aborted)return
        const result=parse(record(data))
        set(prev=>prev?.path===address&&prev.serial===serial&&JSON.stringify(result)===JSON.stringify(prev.result)
          ?prev:{path:address,serial,result})
      }catch(err){
        if(signal.aborted)return
        const code=err instanceof ApiError?err.status:undefined
        const error=code===403?'请在本机 ForChat 中查看。':code===401?'当前连接无权读取，请检查宿主连接。':
          code===404?'没有找到这个项目或条目，请检查地址。':code===0?'无法连接到服务。':code?'服务暂时无法读取内容。':'返回的内容格式有误。'
        set({path:address,serial,error})
      }
    }
    // A visibility change may arrive while the initial read is still pending.
    const once=()=>pending??=load().finally(()=>{pending=undefined})
    reload.current=once
    queueMicrotask(once)
    return ()=>{
      reload.current=undefined
      controller.abort()
    }
  },[path,parse,serial])
  const current=state?.path===path&&state?.serial===serial?state:undefined
  useAutoRefresh(()=>reload.current?.(),pollMs,!!path&&!current?.error,JSON.stringify([path,serial,!!current]))
  return current??{}
}

export function Notice({error,retry}:{error?:string;retry:()=>void}) {
  return <div className="mod-empty host-reader-progress" role={error?'alert':'status'}>
    {error??'正在读取…'}
    {error&&<button className="mod-button" onClick={retry}>重试</button>}
  </div>
}
