import {useState} from 'react'
import {errorText, post, segment} from '../api'

export type TestMediaState={
  delivery:number
  scope:string
  next:string|null
  checks:{id:string;name:string;script:string}[]
}

type Props={run:string;worker:string;policy:TestMediaState;sync:()=>Promise<void>}

export function TestMedia({run,worker,policy,sync}:Props){
  const [editing,edit]=useState(false)
  const [choice,choose]=useState('')
  const [pending,busy]=useState(false)
  const [error,showError]=useState('')
  const granted=policy.checks.find(c=>c.id===policy.next)
  const target=policy.checks.find(c=>c.id===choice)
  async function submit(allow:boolean){
    const check=allow?target:granted
    if(!check||pending)return
    busy(true)
    showError('')
    try{
      await post('/runs/'+segment(run)+'/test-media',{worker,scope:policy.scope,check:check.id,allow})
      edit(false)
      choose('')
    }catch(e){showError(errorText(e))}
    finally{await sync();busy(false)}
  }
  return <section className="obs-block obs-devices" aria-label="测试设备">
    <div className="obs-line">
      <h4>测试设备</h4>
      <span className="spacer"/>
      {!granted&&!editing&&<button className="mod-button" disabled={pending} onClick={()=>edit(true)}>选择测试设备</button>}
    </div>
    {granted?<div className="obs-line">
      <span role="status">{granted.name} · 已授权一次，等待执行</span><span className="spacer"/>
      <button className="mod-button" disabled={pending} onClick={()=>submit(false)}>撤销授权</button>
    </div>:<span className="obs-caption">自动检查默认使用合成音视频。</span>}
    {editing&&!granted&&<>
      <select aria-label="要授权的检查" value={target?.id??''} onChange={e=>choose(e.target.value)} disabled={pending}>
        <option value="">选择本轮已执行的检查</option>
        {policy.checks.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
      {target&&<p>{target.script}</p>}
      <p>下一次执行所选检查时，脚本和子进程可使用真实麦克风和摄像头，可能录音或录像。授权随本轮结束失效。</p>
      <div className="obs-line">
        <button className="mod-button" disabled={pending} onClick={()=>{edit(false);choose('')}}>取消</button>
        <button className="mod-button" disabled={!target||pending} onClick={()=>submit(true)}>仅允许下一次</button>
      </div>
    </>}
    {error&&<p role="alert">{error}</p>}
  </section>
}
