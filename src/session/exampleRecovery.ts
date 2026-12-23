import { useEffect, useMemo, useState } from 'react'
import { runs, type Run, type RunEvent } from '../data/runs'
import { useRecords } from './records'

// The bundled runs are historical snapshots. Model a replacement independently
// so the demo never changes a user's actual directory or uses the project queue.
const examples:Record<string,Record<string,string>>={
  room:{
    'room-w10':'成员列表分页后顺序不一致，同名成员在两页重复出现。',
    'room-w22':'同一申请收到了两次审批结果，第二次写入未被拒绝。',
  },
  portfolio:{'portfolio-w3':'返回列表后图片延迟加载，阅读位置偏移了两张作品。'},
}
const duration=6000
type Changes=Record<string,number>
const key=(run:string,worker:string)=>JSON.stringify([run,worker])

export function exampleRuns(changes:Changes,now:number):Run[] {
  return runs.map(run=>{
    const failures=examples[run.id]
    if(!failures)return run
    const events:RunEvent[]=[]
    const workers=run.workers.map(worker=>{
      const error=failures[worker.id]
      if(!error)return worker
      const at=changes[key(run.id,worker.id)]
      if(at===undefined)return {...worker,state:'waiting' as const,error,delivery:1,action:'检查未通过，等待替换'}
      const complete=now>=at+duration
      events.push({workerId:worker.id,kind:'stop-worker',at,delivery:1,text:error},
        {workerId:worker.id,kind:'replace-worker',at,delivery:2,text:'替换实例，沿用原需求重新检查'})
      if(complete)events.push({workerId:worker.id,kind:'pass',at:at+duration,delivery:2,text:'替换实例已返回复核记录（预演）'})
      return {...worker,state:complete?'done' as const:'running' as const,delivery:2,
        action:complete?'替换后复核通过（预演）':'替换实例正在复核原任务'}
    })
    return {...run,workers,events:events.sort((a,b)=>a.at-b.at)}
  })
}

export function useExampleRecovery() {
  const [changes,save]=useRecords<Changes>('example-replacements',{})
  const [now,at]=useState(Date.now)
  const items=useMemo(()=>exampleRuns(changes,Math.max(Date.now(),now)),[changes,now])
  useEffect(()=>{
    const remaining=Object.values(changes).map(start=>start+duration).filter(end=>end>now)
    if(!remaining.length)return
    const timer=window.setTimeout(()=>at(Date.now()),Math.max(1,Math.min(...remaining)-Date.now()))
    return ()=>window.clearTimeout(timer)
  },[changes,now])
  function replace(runId:string,workerId:string) {
    if(!examples[runId]?.[workerId])return false
    const id=key(runId,workerId)
    save(old=>old[id]!==undefined?old:{...old,[id]:Date.now()})
    return true
  }
  return {items,replace}
}
