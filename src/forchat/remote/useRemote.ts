import {useEffect,useRef,useState} from 'react'
import {errorText,get,post,segment} from '../api'
import {useAutoRefresh} from '../useAutoRefresh'

type Keys={transport?:undefined;username:string;identityFile:string;knownHostsFile:string}
type App={kind:'application';archivePath:string;receiverId:string}
export type Target={host:string;port:number}&(
  App&({transport:'lan';interface:string}|Keys) |
  Keys&{kind?:undefined;siteDirectory:string;remoteDirectory:string;healthUrl:string})
type Version={versionId:string;version:string;digest:string}
export type ProcessInfo={status:'running'|'stopped'|'starting'|'unhealthy'|'failed';pid?:number;
  startedAt?:number;log:string;error?:string}
export type Desktop={status:'available'|'pending'|'approved'|'window'|'declined'|'expired'|'ended'|'failed'|'idle'
  mode?:'view'|'control';invitation?:string;device?:string;error?:string}
export type Receiver={enabled:true;entry:string;port:number;health:string;since:number;projectId?:string
  transport:'lan'|'ssh';interface?:string;listenPort?:number;pairing?:'waiting'|'expired'|'paired'
  discovery?:'starting'|'visible'|'manual'|'off';expiresAt?:number
  desktop?:Desktop;process?:ProcessInfo;current?:Version;busy?:boolean}
export type Connection={ok:boolean;checkedAt:number;entry?:string;system?:string;hostname?:string;current?:Version
  error?:string;process?:ProcessInfo;desktopAvailable?:boolean;checks?:Job['checks']}
export type Job={id:string;action:string;status:string;version?:string;startedAt:number;finishedAt?:number
  error?:string;checks:{phase:string;ok:boolean;status?:number}[];plan?:{target:string}}
export type RemoteState={target:Target|null;receiver?:Receiver;current:Version|null;previous:Version|null
  paired?:boolean;connection?:Connection;history:Job[];desktop?:Desktop}
export type Submit=<T=object>(operation:string,body?:object,connect?:boolean)=>Promise<T|undefined>

export function useRemote(id:string,active:boolean) {
  const path='/projects/'+segment(id)+'/deployment'
  const [state,set]=useState<RemoteState>()
  const [busy,pending]=useState('')
  const [error,fail]=useState('')
  const [offline,disconnected]=useState('')
  const lock=useRef<Promise<void>|null>(null)
  const submitting=useRef(false)
  const due=useRef(0)
  async function read() {
    const next=await get<RemoteState>(path)
    set(next)
    disconnected('')
    return next
  }
  function sync() {
    if(document.hidden||!active||submitting.current||lock.current)return
    const work=async()=>{
      try{
        const next=await read()
        if(next.paired&&next.connection?.ok&&next.history[0]?.status!=='running'
            &&!submitting.current&&Date.now()>=due.current) {
          due.current=Date.now()+10000
          await post(path+'/status',{})
          await read()
        }
      } catch(err) {
        disconnected(errorText(err))
      } finally {lock.current=null}
    }
    lock.current=work()
    return lock.current
  }
  useEffect(()=>{void sync()},[path,active])
  useAutoRefresh(sync,state?.receiver?.desktop||state?.desktop?.status==='pending'?2000:3000,active,path)
  const submit:Submit=async<T,>(operation:string,body={},connect=false)=>{
    if(submitting.current)return
    submitting.current=true
    pending(operation||'configure')
    fail('')
    try{
      await lock.current
      const result=await post<T>(path+(operation?'/'+operation:''),body)
      if(connect){
        pending('probe')
        await post(path+'/probe',{})
      }
      due.current=Date.now()+10000
      return result
    } catch(err){fail(errorText(err))}
    finally {
      try{await read()}catch(err){disconnected(errorText(err))}
      submitting.current=false
      pending('')
    }
  }
  return {path,state,busy,submit,error:offline||error,offline:!!offline}
}

export const timestamp=(time:number)=>new Date(time*1000).toLocaleString('zh-CN',{
  month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,
})
