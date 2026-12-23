import {useCallback,useLayoutEffect,useRef,useSyncExternalStore} from 'react'
import {errorText,get,segment} from '../api'
import {watchRefresh} from '../useAutoRefresh'
import {readVersions,records,type VersionList} from './versions'
export type {AcceptedVersion,Version} from './versions'

type Snapshot<T>={data?:T;error:string;loading:boolean}

// One in-memory reader per visible resource. Two sessions in a project can
// use the same version catalogue without competing requests or persisted data.
function collection<T>(fetchData:(id:string,signal:AbortSignal)=>Promise<T>) {
  const waiting:Snapshot<T>={loading:true,error:''}
  function stream(id:string,key:string) {
    const listeners=new Set<()=>void>()
    let state=waiting
    let unwatch:(()=>void)|undefined
    let pending:AbortController|undefined
    function publish(next:Snapshot<T>) {
      if(next.loading===state.loading&&next.error===state.error&&
        JSON.stringify(next.data)===JSON.stringify(state.data))return
      state=next
      listeners.forEach(listener=>listener())
    }
    async function sync() {
      if(document.hidden||!listeners.size||pending)return
      const controller=new AbortController()
      pending=controller
      try {
        const data=await fetchData(id,controller.signal)
        if(!controller.signal.aborted)publish({data,error:'',loading:false})
      } catch(error) {
        if(!controller.signal.aborted)publish({...state,error:errorText(error),loading:false})
      } finally {
        if(pending===controller)pending=undefined
      }
    }
    function subscribe(listener:()=>void) {
      listeners.add(listener)
      if(!unwatch)queueMicrotask(()=>{
        if(unwatch||!listeners.size)return
        unwatch=watchRefresh(sync,20000)
        void sync()
      })
      return ()=>{
        listeners.delete(listener)
        if(!listeners.size)queueMicrotask(()=>{
          if(listeners.size)return
          unwatch?.()
          unwatch=undefined
          pending?.abort()
          pending=undefined
          readers.delete(key)
        })
      }
    }
    return {read:()=>state,sync,subscribe}
  }
  const readers=new Map<string,ReturnType<typeof stream>>()
  return function useCollection(id:string,active:boolean,generation?:string) {
    const key=JSON.stringify([id,generation])
    const last=useRef<{key:string;state:Snapshot<T>}|undefined>(undefined)
    const listen=useCallback((listener:()=>void)=>{
      if(!active||!id)return ()=>{}
      if(!readers.has(key))readers.set(key,stream(id,key))
      return readers.get(key)!.subscribe(listener)
    },[id,key,active])
    const read=useCallback(()=>active?readers.get(key)?.read()??waiting:
      last.current?.key===key?last.current.state:waiting,[key,active])
    const state=useSyncExternalStore(listen,read)
    useLayoutEffect(()=>{if(active)last.current={key,state}},[active,key,state])
    const refresh=useCallback(()=>{if(active)void readers.get(key)?.sync()},[active,key])
    return {...state,refresh}
  }
}

const useProjectVersions=collection(async (id,signal)=>readVersions(
  await get('/projects/'+segment(id)+'/versions',signal)
))
export const useRunAttachments=collection(async (id,signal)=>{
  const response=await get('/runs/'+segment(id)+'/artifacts',signal)
  if(!Array.isArray(response?.artifacts))throw Error('运行附件列表读取失败。')
  return records(response.artifacts)
})

const empty:VersionList={configured:false,versions:[],accepted:[]}
export function useVersions(projectId:string,active:boolean,acceptedRunId?:string) {
  const {data,loading,error,refresh}=useProjectVersions(projectId,active,acceptedRunId)
  return {...(data??empty),loading,error,refresh}
}
