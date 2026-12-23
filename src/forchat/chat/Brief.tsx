import {useId,useLayoutEffect,useRef,useState} from 'react'
import {ClipboardList,Copy,ListOrdered} from 'lucide-react'
import {DisclosureMark} from '../Disclosure'
import {copyText} from '../../shared/context'
import {IconButton} from '../../shared/ui'
import {MessageText} from './MessageText'
import type {Card} from './taskProtocol'
import './brief.css'

// Numbering is presentation only. Never rewrite the saved acceptance text
// or interpret a list marker as a completed check.
function conditions(text:string) {
  const lines=text.trim().split(/\r?\n/)
  const marker=/^(?:[-*+]\s+(?:\[[ xX]\]\s*)?|\d+[.、）)]\s*(?!\d))/
  const numbered=lines.some(line=>marker.test(line))
  const rows:string[]=[]
  for(const line of lines) {
    if(!line.trim())continue
    if(!rows.length&&lines.length>1&&/^(?:#{1,6}\s+)?验收条件[：:]?$/.test(line.trim()))continue
    if(numbered&&rows.length&&!marker.test(line))rows[rows.length-1]+='\n'+line
    else rows.push(line.trim().replace(marker,'').trim()||line)
  }
  return rows
}

function Criteria({items,limit}:{items:string[];limit?:number}) {
  const [all,expand]=useState(false)
  const rows=limit&&!all?items.slice(0,limit):items
  return <>
    <ol className="brief-list" aria-label="验收条件">
      {rows.map((text,i)=><li key={i}>
        <span aria-hidden className="fc-case-number"/>
        <MessageText text={text}/>
      </li>)}
    </ol>
    {limit&&items.length>limit&&<button type="button" className="brief-more" aria-expanded={all} onClick={()=>expand(!all)}>
      <DisclosureMark/>{all?'收起条件':'查看全部 '+items.length+' 项'}
    </button>}
  </>
}

export function Acceptance({text,limit}:{text:string;limit?:number}) {
  const items=conditions(text)
  if(!items.length)return null
  return <section className="brief-criteria">
    <div className="brief-title"><ListOrdered size={16}/>验收条件<span>{items.length}</span></div>
    <Criteria items={items} limit={limit}/>
  </section>
}

export function Submission({card,workflow,base,onRead}:{
  card:Card;workflow:string;base:string;onRead:()=>void
}) {
  const [view,show]=useState<'requirements'|'acceptance'|null>(null)
  const id=useId()
  const items=conditions(card.acceptance)
  const root=useRef<HTMLElement>(null)
  useLayoutEffect(()=>{
    const target=root.current
    const list=target?.closest('.thread')
    if(view&&list&&target&&target.getBoundingClientRect().bottom>list.getBoundingClientRect().bottom)
      target.scrollIntoView({block:'start'})
  },[view])
  function toggle(key:'requirements'|'acceptance') {
    const checks=key==='acceptance'
    const open=view===key
    const Icon=checks?ListOrdered:ClipboardList
    return <button type="button" aria-controls={id} aria-expanded={open}
      onClick={()=>{onRead();show(open?null:key)}}>
      <Icon size={16}/>{checks?'验收条件':open?'收起下发要求':'查看下发要求'}
      {checks&&<span className="brief-count">{items.length}</span>}<DisclosureMark/>
    </button>
  }
  const label=view==='acceptance'?'验收条件':'下发要求'
  return <section className="host-submission" aria-label="已下发需求" ref={root}>
    <div className="brief-actions">
      {toggle('requirements')}
      {!!items.length&&toggle('acceptance')}
    </div>
    <div id={id} hidden={!view} role="region" aria-label={label}>
      {view&&<>
        <div className="brief-meta">
          <span title={card.workflowId}>{workflow}</span><span className="truncate" title={base}>{base}</span>
          <IconButton icon={Copy} label={'复制'+label} size={14} onClick={()=>copyText(card[view])}/>
        </div>
        {view==='requirements'?<MessageText text={card.requirements}/>:<Criteria items={items}/>}
      </>}
    </div>
  </section>
}
