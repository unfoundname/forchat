import {useCallback,useEffect,useRef,useState} from 'react'
import {errorText,get} from '../api'
import type {Raw} from '../types'
import {useAutoRefresh} from '../useAutoRefresh'

type Result<T>={path:string;value?:T;error:string}
export function useRead<T=Raw>(path:string|undefined,automatic=true,interval=20_000) {
  const [result,set]=useState<Result<T>>()
  const current=useRef<AbortController|null>(null)
  const [pending,mark]=useState(false)
  const read=useCallback(async()=>{
    if(!path||document.hidden||current.current)return
    const request=current.current=new AbortController()
    if(!automatic)mark(true)
    try {
      const value=await get<T>(path,request.signal)
      if(!request.signal.aborted)set(previous=>previous?.path===path&&!previous.error&&
        JSON.stringify(previous.value)===JSON.stringify(value)?previous:{path,value,error:''})
    } catch(reason) {
      if(!request.signal.aborted)set(previous=>({path,error:errorText(reason),
        value:previous?.path===path?previous.value:undefined}))
    } finally {
      if(current.current===request){
        current.current=null
        if(!automatic)mark(false)
      }
    }
  },[path,automatic])
  useEffect(()=>{
    if(automatic)void read()
    else mark(false)
    return ()=>{
      current.current?.abort()
      current.current=null
    }
  },[read,automatic])
  useAutoRefresh(read,interval,automatic&&!!path,path)
  const shown=path&&result?.path===path?result:undefined
  return {value:shown?.value,loading:automatic?!!path&&!shown:pending,error:shown?.error??'',
    reload:read}
}
