import {useCallback,useEffect,useRef,useState} from 'react'
import {inventory,loadSources} from './inventory'
import {errorText,get} from './api'
import {useAutoRefresh} from './useAutoRefresh'
import type {Inventory} from './types'

type Sources=Awaited<ReturnType<typeof loadSources>>
type InFlight={request:AbortController;promise:Promise<Inventory|undefined>;again:boolean}

// Reads triggered by writes join the running request and request one trailing
// snapshot. Never assume a pre-write read can confirm a just-created record.
export function useInventory() {
  const [data,setData]=useState<Inventory>()
  const [problem,warn]=useState('')
  const [loading,setLoading]=useState(true)
  const latest=useRef<InFlight|null>(null)
  const sources=useRef<{value:Sources;time:number}|undefined>(undefined)
  const sync=useCallback((afterWrite=false):Promise<Inventory|undefined>=>{
    if(latest.current) {
      latest.current.again ||= afterWrite
      return latest.current.promise
    }
    const request=new AbortController()
    const {signal}=request
    const job:InFlight={request,promise:Promise.resolve(undefined),again:false}
    latest.current=job
    if(afterWrite)setLoading(true)
    job.promise=(async()=>{
      let snapshot:Inventory|undefined
      do {
        job.again=false
        try {
          const cached=sources.current
          const reload=!cached||Date.now()-cached.time>=18000||afterWrite
          // Wait for all outstanding reads even if one fails. The next poll
          // must not race a slow projects or templates request.
          const [workspace,extras]=await Promise.allSettled([
            get('/workspace',signal),reload?loadSources(signal):Promise.resolve(cached.value),
          ])
          if(signal.aborted)return
          if(workspace.status==='rejected')throw workspace.reason
          if(extras.status==='rejected')throw extras.reason
          const next=inventory(workspace.value,extras.value.directory,extras.value.catalog)
          if(signal.aborted)return
          if(reload)sources.current={value:extras.value,time:Date.now()}
          if(!job.again) {
            snapshot=next
            setData(previous=>previous&&JSON.stringify(previous)===JSON.stringify(next)?previous:next)
            warn('')
          }
        }catch(error){
          if(!signal.aborted)warn(errorText(error))
        }
        afterWrite=job.again
      }while(job.again&&!signal.aborted)
      return snapshot
    })().finally(()=>{
      if(latest.current===job){latest.current=null;setLoading(false)}
    })
    return job.promise
  },[])
  const refresh=useCallback(()=>sync(true),[sync])
  useEffect(()=>{
    let mounted=true
    queueMicrotask(()=>{if(mounted&&!document.hidden)void sync()})
    return ()=>{mounted=false;latest.current?.request.abort();latest.current=null}
  },[sync])
  useAutoRefresh(()=>sync(),3000)
  return {data,problem,refresh,loading}
}
