import {useLayoutEffect,useRef} from 'react'
import {DisclosureSummary} from '../Disclosure'

export function Thinking({text,pending=false,onRead}:{text?:string;pending?:boolean;onRead:()=>void}) {
  const body=useRef<HTMLDivElement>(null)
  const follow=useRef(true)
  function end(){
    const el=body.current
    if(el?.clientHeight&&follow.current)el.scrollTop=el.scrollHeight
  }
  useLayoutEffect(end,[text])
  if(!text)return pending?<p className="submitted" role="status">正在分析消息…</p>:null
  return <details className="fc-thinking" data-pending={pending} onToggle={e=>{
    if(e.currentTarget.open){
      onRead()
      if(pending)end()
    }
  }}>
    <DisclosureSummary>{pending?'思考中':'思考过程'}</DisclosureSummary>
    <div className="fc-thinking-body" ref={body} data-scroll tabIndex={0} onScroll={e=>{
      const el=e.currentTarget
      follow.current=el.scrollHeight-el.scrollTop-el.clientHeight<18
    }}>{text}</div>
  </details>
}
