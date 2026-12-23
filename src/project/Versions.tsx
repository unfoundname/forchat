import { useState } from 'react'
import { ChevronDown, ChevronRight, Columns2, Copy, Filter, GitBranch, MessageSquare, Network, PanelRightOpen, Search } from 'lucide-react'
import { suggestPair } from './DeliveryReview'
import { sampleOf } from '../data/sessionSamples'
import type { Run } from '../data/runs'
import type { Monitor } from '../dispatch/model'
import { Glyph, type GlyphName } from '../shared/Glyph'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Menu } from '../shared/ui'
import { hasResult, isProcessing, machineStage, projectVersions, runStage } from './versionModel'
import './versions.css'

const artifactIcons: Record<string,GlyphName> = {
  room:'orchestrator',transfer:'archive',search:'search',profile:'review',notify:'audio',voice:'headset',unread:'browser',
  harbor:'book',lighthouse:'write',portfolio:'image',archive:'archive',sources:'document',
}

type Props = {
  history:ReturnType<typeof projectVersions>
  accepted:string[]
  monitor:Monitor
  track:Monitor['select']
}

export function Versions({history,accepted,monitor,track}:Props) {
  const [query,setQuery] = useState('')
  const [filter,setFilter] = useState('全部')
  const {rows,versions,parents,children} = history
  const terms = query.trim().toLowerCase().split(/\s+/)
  function show(run:Run) {
    if (hasResult(run) || (!run.submittedAt && run.status==='running')) monitor.discuss(run)
    else track(run)
  }
  const results = rows.filter(({run,session,version})=>{
    const stage = runStage(run,accepted)
    if (filter==='当前运行' ? !isProcessing(run) : filter!=='全部' && filter!==stage) return false
    const value = [run.id,session.title,run.title,run.workflow,run.workflowVersion,
      sampleOf(run)?.artifactTitle,'v'+version,stage,run.error].join(' ').toLowerCase()
    return terms.every(term=>value.includes(term))
  })
  const options = [...new Set(['全部',...(rows.some(v=>isProcessing(v.run)) ? ['当前运行'] : []),
    ...rows.map(({run})=>runStage(run,accepted)),filter])]
  return <section className="work-results versions">
    <div className="version-tools">
      <label className="need-search"><Search size={16}/>
        <input type="text" aria-label="搜索交付物" placeholder="搜索交付物、会话或运行版本"
          value={query} onChange={e=>setQuery(e.target.value)}/>
      </label>
      <Menu label="筛选运行状态" className="version-filter"
        choices={options.map(name=>({label:name,selected:name===filter,action:()=>setFilter(name)}))}>
        <Filter size={14}/>{filter}<ChevronDown size={13}/>
      </Menu>
      <button className="review-launch" onClick={()=>monitor.browse({...monitor.workspace!,compare:suggestPair(history)})}>
        <Columns2 size={15}/>并排验收</button>
    </div>
    {results.map(({run,session,order,version})=>{
      const stage = runStage(run,accepted)
      const sample = sampleOf(run)
      const machine = machineStage(run)
      const active = isProcessing(run)
      const preview = !run.submittedAt && run.status==='running'
      const title = hasResult(run) || preview ? sample?.artifactTitle ?? run.title : run.title
      const earlier = parents.get(run.id) ?? []
      const next = children.get(run.id) ?? []
      const links = [
        ...earlier.map(link=>({v:versions.get(link.id)!,label:link.kind==='retry'?'重试自':link.kind==='revision'?'返修自':'起始基线'})),
        ...next.map(child=>{
          const edge = parents.get(child.id)?.find(link=>link.id===run.id)
          return {v:versions.get(child.id)!,label:edge?.kind==='retry'?'重试':edge?.kind==='revision'?'返修':'基于此版'}
        }),
      ]
      const label = stage==='已通过' ? '人工验收通过' : stage==='待验收' ? '候选交付' : stage==='已反馈' ? '' : preview ? '阶段预览' : ''
      const source=earlier[0]?.kind
      const actions:ContextAction[]=[
        {label:'打开来源会话',icon:MessageSquare,action:()=>monitor.openSession(session.id,run)},
        {label:'查看运行拓扑',icon:Network,action:()=>track(run)},
        {label:'复制运行编号',icon:Copy,action:()=>copyText(run.id),separator:true},
        {label:'复制需求内容',icon:Copy,action:()=>copyText(sample?.request || run.title)},
      ]
      if (hasResult(run)||preview) actions.unshift({label:preview?'查看阶段预览':'查看交付物',icon:PanelRightOpen,action:()=>show(run)})
      if(hasResult(run))actions.splice(1,0,{label:'并排验收',icon:Columns2,
        action:()=>monitor.browse({...monitor.workspace!,compare:suggestPair(history,run.id)})})
      return <article key={run.id} className="project-version" aria-label={run.title} data-run={run.id}
        onContextMenu={event=>menuFor(event,actions)}>
        <div className="outputs version-preview">
          <button onClick={()=>show(run)} title={hasResult(run) ? '查看交付 '+title : preview ? '查看阶段预览' : '查看运行详情'}>
            <Glyph glyph={artifactIcons[run.id] ?? (active?'orchestrator':'document')}/>
            <span className="output-name">
              <b className="truncate">{title}</b>
              <small className="truncate">{session.title}　 第 {order} 次运行</small>
            </span>
            <span className="version-status">
              <b>V{version}</b><span>{stage}</span>
            </span>
            <ChevronRight size={15}/>
          </button>
        </div>
        <div className="version-actions">
          <button title="打开来源会话" onClick={()=>monitor.openSession(session.id,run)}><MessageSquare size={14}/>来源会话</button>
          <button title={'查看运行 '+run.id} onClick={()=>track(run)}>
            <Network size={14}/><span className="truncate">{run.workflow}{run.workflowVersion && ' v'+run.workflowVersion}</span>
          </button>
          {!!links.length && <details>
            <summary><GitBranch size={14}/>{source==='retry'?'重试来源':source==='revision'?'返修来源':source==='base'?'起始版本':'后续版本'}<ChevronDown size={13}/></summary>
            <div className="version-links">
              {links.map(({v,label})=><button key={v.run.id} onClick={()=>show(v.run)} title={v.session.title+' / '+v.run.title}>
                <span>{label}</span>
                <strong>V{v.version}</strong><span className="truncate">{v.session.id!==session.id ? v.session.title+' / ' : ''}{v.run.title}</span>
                <small>{runStage(v.run,accepted)}</small><ChevronRight size={13}/>
              </button>)}
            </div>
          </details>}
          {(machine || label) && <span className="version-note">{[machine,label].filter(Boolean).join(' · ')}</span>}
        </div>
        {run.status==='failed' && run.error && <p className="run-error">{run.error}</p>}
      </article>
    })}
    {!results.length && <p className="need-empty">{rows.length ? '没有匹配的运行或交付物' : '会话启动任务后，运行和交付版本会显示在这里。'}</p>}
  </section>
}

