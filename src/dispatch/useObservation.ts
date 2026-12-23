import {useLayoutEffect, useReducer, useRef, useState} from 'react'
import type {ConversationStore} from '../session/model'
import type {Run} from '../data/runs'

type Snapshot=Pick<ConversationStore,'records'|'filesFor'|'list'|'inbox'|'revisions'|'accepted'|'forRun'|'projects'|'repositories'> & {at:number}

function capture(store:ConversationStore):Snapshot {
  const {records,filesFor,list,inbox,revisions,accepted,forRun,projects,repositories}=store
  return {records,filesFor,list,inbox,revisions,accepted,forRun,projects,repositories,at:Date.now()}
}

// A paused workspace observes one coherent point in time. Commands are always
// checked against the latest live model, even when invoked from an old menu.
export function useObservation(store:ConversationStore,id:string,paused:boolean,visible:boolean,openIds:string[]) {
  const [held,save]=useState<Record<string,Snapshot>>({})
  const [refreshId,refresh]=useReducer(n=>n+1,0)
  const latest=useRef(store)
  const requested=useRef(false)
  const [notice,show]=useState<{id:string;text:string}>()
  const all=openIds.join('/')
  useLayoutEffect(()=>{latest.current=store})
  useLayoutEffect(()=>{
    const force=requested.current
    requested.current=false
    save(old=>{
      const keys=Object.keys(old)
      const retained=keys.filter(key=>openIds.includes(key)&&(key!==id||paused))
      const update=visible&&paused&&(force||!old[id])
      if(!update&&retained.length===keys.length)return old
      const next:Record<string,Snapshot>={}
      for(const key of retained)next[key]=old[key]
      if(update)next[id]=capture(latest.current)
      return next
    })
  },[id,visible,paused,all,refreshId])
  const current=visible&&paused?held[id]:undefined
  function once() {
    latest.current.refreshClock()
    if(!current)return
    requested.current=true
    refresh()
  }
  function changed(run:Run,workerId?:string) {
    const real=latest.current.records.find(r=>r.id===run.id)
    const worker=workerId?real?.workers.find(w=>w.id===workerId):undefined
    const previous=workerId?run.workers.find(w=>w.id===workerId):undefined
    return !real||real.status!==run.status||real.retriedBy!==run.retriedBy
      ||worker?.state!==previous?.state||worker?.delivery!==previous?.delivery||worker?.stopped!==previous?.stopped
  }
  function guard(run:Run,workerId?:string) {
    if(!changed(run,workerId))return true
    once()
    show({id,text:'执行状态已变化，本次操作未执行。已显示最新记录。'})
    return false
  }
  useLayoutEffect(()=>{
    if(!notice)return
    const timer=window.setTimeout(()=>show(undefined),4500)
    return ()=>clearTimeout(timer)
  },[notice])
  const view:ConversationStore={
    ...store,...current,
    control:(run,kind,worker,text)=>{
      if(!guard(run,worker))return false
      const ok=latest.current.control(run,kind,worker,text)
      once()
      return ok
    },
    retry:run=>{
      if(!guard(run))return
      const result=latest.current.retry(run)
      once()
      return result
    },
    continueExample:run=>{
      if(!guard(run))return
      const result=latest.current.continueExample(run)
      once()
      return result
    },
  }
  return {view,asOf:current?.at,refreshOnce:once,notice:notice?.id===id?notice.text:undefined}
}
