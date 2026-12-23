import { useLayoutEffect } from 'react'
import { useListSetting,useReadingPosition } from './listMemory'
import { ArrowDown, ArrowUp, CheckCircle2, ChevronDown, CircleAlert, CircleStop, Copy, Folder, History,
  MessageSquare, Network, Replace, RotateCcw, Search, X } from 'lucide-react'
import type { Incident } from './incidents'
import type { Monitor } from './model'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { IconButton, Menu } from '../shared/ui'
import { canRetry } from '../session/runtime'
import './incidents.css'

const states={open:'待处理',recovering:'恢复中',resolved:'已恢复',stopped:'已停止',all:'全部记录'}
const icons={open:CircleAlert,recovering:History,resolved:CheckCircle2,stopped:CircleStop}
export const needsAction=(i:Incident)=>i.state==='open'&&!i.successor
const target=(i:Incident)=>i.worker?.id??i.run.workers.find(w=>!w.parent)?.id

export function IncidentList({monitor,items}:{monitor:Monitor;items:Incident[]}) {
  const key=monitor.pageId+'/issues/'+monitor.issueGroup
  const [state,filter]=useListSetting<keyof typeof states>(key+'/filter','all')
  const [query,search]=useListSetting(key+'/query','')
  const [scope,choose]=useListSetting(key+'/scope','')
  const [limit,more]=useListSetting(key+'/limit',60)
  const terms=query.trim().toLocaleLowerCase().split(/\s+/)
  const pool=items.filter(i=>(!scope||scope===i.run.project)&&terms.every(t=>i.keywords.includes(t)))
  const matches=(i:Incident,k:keyof typeof states)=>k==='all'||(k==='open'?needsAction(i):i.state===k)
  const results=pool.filter(i=>matches(i,state))
  const index=results.findIndex(i=>i.id===monitor.focusedIssue?.id)
  const move=(i:Incident)=>monitor.diagnose(i.run,target(i),i.id)
  const subset=results.slice(0,limit)
  const rows=useReadingPosition(JSON.stringify([key,state,query,scope]),JSON.stringify(subset.map(i=>i.id)),subset[index]?.id)
  function step(dir:number) {
    if(!results.length)return
    const next=index<0?(dir<0?results.length-1:0):(index+dir+results.length)%results.length
    more(n=>Math.max(n,next+1))
    move(results[next])
  }
  useLayoutEffect(()=>{
    if(index>=limit)more(index+1)
  },[monitor.run.id,monitor.worker?.id,index,limit])
  function repair(i:Incident):ContextAction|undefined {
    if(i.successor)return {label:'查看重试',icon:History,action:()=>monitor.select(i.successor!,i.successor!.workers[0].id)}
    if(canRetry(i.run))return {label:'重试原需求',icon:RotateCcw,action:()=>{
      const next=monitor.store.retry(i.run)
      if(next)monitor.select(next,next.workers[0].id)
    }}
    if(needsAction(i)&&i.worker?.parent&&i.worker.state!=='done'&&['running','paused'].includes(i.run.status)){
      return {label:i.run.submittedAt==null?'预演替换':'替换实例',icon:Replace,action:()=>{
        if(monitor.store.control(i.run,'replace-worker',i.worker!.id))move(i)
      }}
    }
  }
  return <section className="incident-list" aria-label="异常记录">
    <div className="incident-bar">
      <Menu label="筛选异常状态" className="incident-filter" align="left" choices={(Object.keys(states) as (keyof typeof states)[]).map(k=>({
        label:states[k]+'　'+pool.filter(i=>matches(i,k)).length,selected:state===k,action:()=>filter(k)
      }))}>{states[state]}<small>{results.length}</small><ChevronDown size={13}/></Menu>
      <Menu label="筛选异常项目" className="incident-filter" align="left" filterLabel="搜索异常项目" choices={['',...new Set(items.map(i=>i.run.project))].map(name=>({
        label:name||'全部项目',selected:scope===name,action:()=>choose(name)
      }))}><Folder size={14}/><span className="truncate">{scope||'全部项目'}</span><ChevronDown size={13}/></Menu>
      <label className="incident-search" data-no-context>
        <Search size={15}/><input type="search" placeholder="查找任务、实例或失败原因" aria-label="搜索异常"
          value={query} onChange={e=>search(e.target.value)} onKeyDown={e=>{
            if(e.key==='Enter'&&!e.nativeEvent.isComposing)step(e.shiftKey?-1:1)
            if(e.key==='Escape'&&query){e.stopPropagation();search('')}
          }}/>
        {query&&<IconButton icon={X} size={13} label="清除异常搜索" onClick={()=>search('')}/>}
      </label>
      <div className="incident-step">
        <small>{index<0?'–':index+1} / {results.length}</small>
        <IconButton label="上一条异常" icon={ArrowUp} size={15} disabled={!results.length} onClick={()=>step(-1)}/>
        <IconButton label="下一条异常" icon={ArrowDown} size={15} disabled={!results.length} onClick={()=>step(1)}/>
      </div>
    </div>
    <div className="incident-items" ref={rows}>
      {subset.map((i,n)=>{
        const Icon=icons[i.state]
        const recovery=repair(i)
        const round=i.worker?'第 '+i.delivery+' 轮交付':'整轮运行'
        const describe=[i.run.project,i.run.title,i.path.join(' / '),round,i.detail].join('\n')
        return <div className="incident-line" key={i.id} data-reading-key={i.id} data-incident-worker={target(i)} data-chosen={index===n}
          onContextMenu={e=>menuFor(e,[
            {label:'定位异常实例',icon:Network,action:()=>move(i)},
            {label:'打开来源会话',icon:MessageSquare,action:()=>monitor.discuss(i.run)},
            {label:'复制排查信息',icon:Copy,action:()=>void copyText(describe)},
            ...recovery?[{...recovery,separator:true}]:[],
          ])}>
          <button aria-pressed={index===n} onClick={()=>move(i)} className="incident-row" title={describe}>
            <Icon size={16}/>
            <span><b className="truncate">{i.title}</b><small className="truncate">{i.run.project} · {i.worker?.name??i.run.workflow}{i.worker&&' · 第 '+i.delivery+' 轮'}</small></span>
            <span><span className="truncate">{i.detail}</span><small className="truncate">{i.path.slice(0,-1).join(' / ')||i.run.title}</small></span>
            <span className="incident-outcome">{i.successor&&i.state==='open'?'重试未通过':states[i.state]}
              <small>{i.affected?'涉及 '+i.affected+' 个下游':i.run.submittedAt==null?'示例':i.at?new Date(i.at).toLocaleTimeString('zh-CN',{hour12:false}):''}</small>
            </span>
          </button>
          {recovery&&<button className="incident-act" aria-label={recovery.label+' '+i.title} onClick={recovery.action}>
            {recovery.icon&&<recovery.icon size={14}/>}<span>{recovery.label}</span>
          </button>}
        </div>
      })}
      {!results.length&&<div className="incident-empty"><span>{items.length?'没有符合条件的异常':'当前没有异常记录'}</span>
        {items.length>0&&<button onClick={()=>{filter('all');choose('');search('')}}>清除筛选</button>}
      </div>}
      {results.length>limit&&<button className="incident-more" onClick={()=>more(n=>n+60)}>显示更多记录</button>}
    </div>
  </section>
}
