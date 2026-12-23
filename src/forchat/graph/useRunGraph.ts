import { useCallback, useSyncExternalStore } from 'react'
import { get, segment } from '../api'
import { watchRefresh } from '../useAutoRefresh'
import type { Raw } from '../types'

export interface RunGraph extends Raw {
  nodes: Raw[]
  timeline: Raw[]
  revision?:string
  executor_status?:string
  finished?:boolean
  delivery?:Raw
}

type State={graph?:RunGraph;loading:boolean;error:string}
const initial:State={loading:true,error:''}
const inactive:State={loading:false,error:''}
const object=(v:unknown):v is Raw=>!!v&&typeof v==='object'&&!Array.isArray(v)

// The server always sends a complete set of nodes, but may send only later
// timeline entries. A fresh generation can replace the journal at any point.
export function mergeGraph(before:RunGraph|undefined,json:Raw):RunGraph|undefined {
  if(!object(json))throw Error('服务器返回的拓扑格式不完整。')
  if(json.unchanged===true){
    if(!before?.revision||before.revision!==json.revision)return
    // Publication is separate from the journal. Refresh the full delivery
    // rather than combining a new report path with the previous SHA-256.
    if('report_file' in json&&(json.report_file??null)!==(before.delivery?.report_file??null))return
    const executor_status=typeof json.executor_status==='string'?json.executor_status:before.executor_status
    const finished=typeof json.finished==='boolean'?json.finished:before.finished
    if(before.executor_status===executor_status&&before.finished===finished)return before
    return {...before,executor_status,finished}
  }
  if('append_to' in json&&(!before?.revision||json.append_to!==before.revision))return
  if(!Array.isArray(json.nodes)||!json.nodes.every(object))throw Error('服务器未返回有效的实例列表。')
  if(json.timeline!=null&&(!Array.isArray(json.timeline)||!json.timeline.every(object)))
    throw Error('服务器返回的运行时间线无效。')
  const timeline=json.timeline??[]
  const {append_to,...body}=json
  return {...body,nodes:json.nodes,timeline:append_to&&before?[...before.timeline,...timeline]:timeline,
    revision:typeof json.revision==='string'?json.revision:undefined,
    executor_status:typeof json.executor_status==='string'?json.executor_status:undefined,
    finished:typeof json.finished==='boolean'?json.finished:undefined,
    delivery:object(json.delivery)?json.delivery:undefined}
}

async function fetchGraph(runId:string,previous:RunGraph|undefined,signal?:AbortSignal){
  const url='/runs/'+segment(runId)+'/graph?timeline=1'
  const path=previous?.revision?url+'&revision='+encodeURIComponent(previous.revision):url
  const response=await get(path,signal)
  const next=mergeGraph(previous,response)
  if(next)return next
  // Never append a delta from a different journal cursor.
  if(previous){
    const full=mergeGraph(undefined,await get(url,signal))
    if(full)return full
  }
  throw Error('运行历史已变化，未能重新读取完整拓扑。')
}

// A command's fresh preflight must wait for any graph poll of that same
// run. Queue only the reads; unrelated projects can proceed independently.
const pendingReads=new Map<string,Promise<void>>()
export async function readGraph(runId:string,previous?:RunGraph,signal?:AbortSignal){
  const operation=(pendingReads.get(runId)??Promise.resolve()).then(()=>{
    signal?.throwIfAborted()
    return fetchGraph(runId,previous,signal)
  })
  const tail=operation.then(()=>{},()=>{})
  pendingReads.set(runId,tail)
  try{return await operation}
  finally{if(pendingReads.get(runId)===tail)pendingReads.delete(runId)}
}

// Visible consumers of the same run (e.g. a graph and an evidence panel)
// share one polling stream. No graph, timeline or delivery is persisted.
const streams=new Map<string,ReturnType<typeof feed>>()
function feed(id:string){
  let current=initial
  const listeners=new Set<()=>void>()
  let pending:AbortController|undefined
  let unwatch:(()=>void)|undefined
  let reread=false
  const publish=(next:State)=>{
    if(current.loading===next.loading&&current.error===next.error&&current.graph===next.graph)return
    current=next
    listeners.forEach(fn=>fn())
  }
  function pause(){
    reread=false
    pending?.abort()
    pending=undefined
  }
  async function update(force=false){
    if(!listeners.size||document.hidden)return
    if(pending){reread ||= force;return}
    const request=new AbortController()
    pending=request
    if(force||!current.graph)publish({...current,loading:true})
    try {
      const graph=await readGraph(id,force?undefined:current.graph,request.signal)
      if(request!==pending)return
      publish({graph,error:'',loading:false})
    }catch(error){
      if(request!==pending)return
      publish({...current,loading:false,error:error instanceof Error?error.message:'无法更新运行拓扑。'})
    }finally{
      if(request===pending){
        pending=undefined
        if(reread){
          reread=false
          void update(true)
        }
      }
    }
  }
  const visibility=()=>{if(document.hidden)pause()}
  const subscribe=(listener:()=>void)=>{
    listeners.add(listener)
    if(listeners.size===1){
      unwatch=watchRefresh(()=>update(),3000)
      document.addEventListener('visibilitychange',visibility)
      queueMicrotask(()=>{if(listeners.size&&!pending)void update()})
    }
    return ()=>{
      listeners.delete(listener)
      if(listeners.size)return
      unwatch?.()
      pause()
      document.removeEventListener('visibilitychange',visibility)
      streams.delete(id)
    }
  }
  return {subscribe,read:()=>current,refresh:()=>void update(true)}
}

export function useRunGraph(runId:string|undefined,active=true) {
  const id=active?runId:undefined
  const subscribe=useCallback((fn:()=>void)=>{
    if(!id)return ()=>{}
    if(!streams.has(id))streams.set(id,feed(id))
    return streams.get(id)!.subscribe(fn)
  },[id])
  const read=useCallback(()=>id?streams.get(id)?.read()??initial:inactive,[id])
  const refresh=useCallback(()=>{if(id)streams.get(id)?.refresh()},[id])
  const state=useSyncExternalStore(subscribe,read)
  return {...state,refresh}
}
