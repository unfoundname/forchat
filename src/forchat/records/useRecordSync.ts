import {useEffect,useLayoutEffect,useRef,useState} from 'react'
import {get,errorText} from '../api'
import {useAutoRefresh} from '../useAutoRefresh'

type Options<T>={
  path:string
  active:boolean
  parse:(value:unknown)=>T
  waitMs?:number
  refreshKey?:string
}
type State<T>={path:string;value?:T;loading:boolean;error:string}

// Share a single in-flight guard between the initial read, visibility sync
// and the explicit error retry. Inactive tabs keep their last good snapshot.
export function useRecordSync<T>({path,active,parse,waitMs=8000,refreshKey}:Options<T>) {
  const parser=useRef(parse)
  useLayoutEffect(()=>{parser.current=parse},[parse])
  const [state,update]=useState<State<T>>({path,loading:true,error:''})
  const pending=useRef<AbortController|undefined>(undefined)
  async function read() {
    if(!active||document.hidden&&waitMs>0||pending.current)return
    const request=new AbortController()
    pending.current=request
    update(old=>old.path!==path?{path,loading:true,error:''}:
      !old.error&&old.value!==undefined?old:{...old,loading:true})
    try {
      const raw=await get(path,request.signal)
      if(request.signal.aborted)return
      const value=parser.current(raw)
      update({path,value,error:'',loading:false})
    }catch(error){
      if(request.signal.aborted)return
      update(old=>({path,value:old.path===path?old.value:undefined,error:errorText(error),loading:false}))
    }finally{
      if(request===pending.current)pending.current=undefined
    }
  }
  useEffect(()=>{
    if(!active)return
    let mounted=true
    queueMicrotask(()=>{if(mounted)void read()})
    return ()=>{
      mounted=false
      pending.current?.abort()
      pending.current=undefined
    }
  },[path,active,refreshKey])
  useAutoRefresh(read,waitMs,active&&waitMs>0,path)
  const current=state.path===path?state:{path,loading:true,error:''}
  return {value:current.value,error:current.error,loading:current.loading,retry:read}
}
