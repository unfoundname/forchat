import type {Raw} from '../types'
import {string} from './projection'

export function CheckResults({checks}:{checks:Raw[]}) {
  if(!checks.length)return null
  return <ul className="live-checks" aria-label="检查明细">
    {checks.map(({name,status,exit_code,elapsed_ms,error},index)=>{
      const label=status==='pass'?'通过':status==='fail'?'未通过':status==='not_run'?'未执行':'状态未知'
      const prefix=string(name)+'，'
      const note=string(error).startsWith(prefix)?string(error).slice(prefix.length):string(error)
      const duration=typeof elapsed_ms==='number'&&elapsed_ms>=0&&status!=='not_run'?
        elapsed_ms>=1000?Number((elapsed_ms/1000).toFixed(2))+' s':elapsed_ms+' ms':''
      return <li key={index} data-status={string(status)}>
        <span>{string(name)}</span><small>{label}</small>
        <small>{duration}</small>
        {status==='fail'&&typeof exit_code==='number'&&<small className="live-check-note">退出码 {exit_code}</small>}
        {note&&<p className="live-check-note">{note}</p>}
      </li>
    })}
  </ul>
}
