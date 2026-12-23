import { useState, type ReactNode } from 'react'
import {
  ArrowLeftRight, ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, Download,
  Copy, GitFork, History, Settings2, TrendingUp,
} from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Glyph } from '../shared/Glyph'
import { IconButton, Menu } from '../shared/ui'
import { Workspace } from '../workspace/Workspace'
import { usePreference } from '../shared/preferences'
import type { WorkflowSnapshot as Snapshot } from '../studio/versions'
import type { StudioHeader } from '../studio/FlowStudio'
import { changeSet, compareSnapshots, type Change, type FieldValue } from './versionDiff'
import { VersionMap, changeMarks } from './VersionMap'
import { VersionRuns } from './versionRuns'
import type { Run } from '../data/runs'
import './versions.css'

interface Props {
  versions:Snapshot[]
  runs:Run[]
  track:(run:Run)=>void
  heading:StudioHeader
  tabs:ReactNode
  showStats:(before:Snapshot,after:Snapshot)=>void
}

const date = (at:string)=>new Intl.DateTimeFormat('zh-CN',{
  year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,
}).format(new Date(at))

function snapshotActions(snapshot:Snapshot):ContextAction[] {
  const {revisionId,previousVersion,previousRevisionId,at,server}=snapshot
  const workflowId=snapshot.workflowId??snapshot.flow.id
  return [
    {label:'复制版本号',icon:Copy,action:()=>copyText(snapshot.version)},
    {label:'复制版本说明',icon:Copy,action:()=>copyText(snapshot.note)},
    {label:'复制版本来源',icon:History,action:()=>copyText(JSON.stringify({
      workflowId,version:snapshot.version,revisionId,previousVersion,previousRevisionId,at,
      draftId:server?.id,baseId:server?.baseId,
    },null,2))},
  ]
}

function VersionSelector({versions,snapshot,baseline,choose,changes,pick,runs,track,renamed,swap}:{
  runs:Run[];track:(run:Run)=>void;renamed:boolean
  swap:()=>void
  versions:Snapshot[]; snapshot:Snapshot;baseline?:boolean;choose:(next:Snapshot)=>void
  changes:Change[];pick:(key:string)=>void
}) {
  const [more,setMore]=useState(false)
  return <div className="version-selector" data-details={more} onContextMenu={e=>menuFor(e,[
    {label:'对调版本',icon:ArrowLeftRight,action:swap},...snapshotActions(snapshot),
  ])}>
    <div className="version-summary">
      <span>{baseline?'基准':'目标'}</span>
      <Menu label={baseline?'选择基准版本':'选择目标版本'}
        className="mod-button version-pick" align={baseline?'left':'right'}
        choices={[...versions].reverse().map(s=>({
          label:'v'+s.version+'　'+date(s.at), selected:s===snapshot, action:()=>choose(s),
        }))}>
        v{snapshot.version}<ChevronDown size={16}/>
      </Menu>
      {snapshot === versions.at(-1) && <span className="version-current">当前</span>}
      <span className="spacer"/>
      <time dateTime={snapshot.at}>{date(snapshot.at)}</time>
    </div>
    {renamed && <b className="version-original-name">{snapshot.flow.name}</b>}
    <details className="version-source">
      <summary>{snapshot.sample?'示例快照':'本地修订'}{snapshot.previousVersion?'，源自 v'+snapshot.previousVersion:'，初始版本'}</summary>
      <div>工作流 ID　{snapshot.workflowId??snapshot.flow.id}</div>
      <div>修订 ID　{snapshot.revisionId}</div>
      {snapshot.previousRevisionId && <div>上次修订　{snapshot.previousRevisionId}</div>}
      {snapshot.server && <><div>服务端草稿　{snapshot.server.id}</div><div>来源包　{snapshot.server.baseId}</div></>}
    </details>
    <p>{snapshot.note}</p>
    <VersionMap snapshot={snapshot} changes={changes} pick={pick}/>
    <div className="version-overview">
      <div className="version-stats">
        <span>{snapshot.workers.length} 个 Worker</span>
        <span>{snapshot.flow.edges.length} 条派发关系</span>
        <span>{snapshot.flow.hooks.length} 个 Hooks</span>
        {snapshot.flow.maxDepth && <span>深度上限 {snapshot.flow.maxDepth}</span>}
        {snapshot.flow.maxWorkers && <span>实例上限 {snapshot.flow.maxWorkers}</span>}
      </div>
      <VersionRuns runs={runs} version={snapshot.version} track={track}/>
      <button className="version-note-toggle" aria-expanded={more} onClick={()=>setMore(!more)}>
        {more?'收起':'版本说明'}<ChevronDown size={12}/>
      </button>
    </div>
  </div>
}

function Value({value,other,old}: {value?:FieldValue; other?:FieldValue; old?:boolean}) {
  const Tag = old ? 'del' : 'ins'
  if (value === undefined) return <span className="mod-muted">{old ? '尚未加入' : '已移除'}</span>
  if (!value.length) return <span className="mod-muted">未配置</span>
  if (Array.isArray(value)) return <div className="version-list">
    {value.map((v,i)=>Array.isArray(other)&&other.includes(v)
      ? <span key={i}>{v}</span> : <Tag key={i}>{v}</Tag>)}
  </div>
  if (typeof other !== 'string' || !other) return <Tag>{value}</Tag>
  // Keep unchanged text visible on both sides, emphasize the edited passage.
  const a=Array.from(value), b=Array.from(other)
  let start=0, tail=0
  while (start<a.length && a[start]===b[start]) start++
  while (tail<Math.min(a.length,b.length)-start && a.at(-1-tail)===b.at(-1-tail)) tail++
  return <span>{a.slice(0,start).join('')}<Tag>{a.slice(start,a.length-tail).join('')}</Tag>
    {a.slice(a.length-tail).join('')}</span>
}

const fieldText=(value?:FieldValue)=>Array.isArray(value)?value.join('\n'):value??''

function ChangeRow({change,before,after,opened,toggle,bulk}: {
  change:Change;before:string;after:string;opened:boolean;toggle:()=>void
  bulk:ContextAction
}) {
  const Icon=change.area==='工作流'?Settings2:GitFork
  const Mark=changeMarks[change.type]
  const summary = change.area==='Worker'
    ? change.fields.map(f=>f.label).join('、') : change.area
  return <section className="version-change" onContextMenu={e=>menuFor(e,[
    {label:opened?'收起此项':'展开此项',icon:opened?ChevronDown:ChevronRight,action:toggle},
    bulk,
    {label:'复制此项差异',icon:Copy,separator:true,action:()=>copyText([
      change.title,...change.fields.map(f=>[f.label,'v'+before+'  '+fieldText(f.before),'v'+after+'  '+fieldText(f.after)].join('\n')),
    ].join('\n'))},
  ])}>
    <button className="version-change-title" id={'version-change-'+change.key} aria-expanded={opened} onClick={toggle}>
      <ChevronRight className="row-caret" size={14}/>
      <span className="version-symbol">{change.glyph?<Glyph glyph={change.glyph}/>:<Icon size={18}/>}</span>
      <b>{change.title}</b>
      <span className="version-description truncate">{summary}</span>
      <span className="spacer"/>
      <span className="version-mark"><Mark size={13}/>{change.type}</span>
    </button>
    {opened && <div className="version-fields">
      <div className="version-field-labels">
        <span>配置项</span><span>v{before}</span><span>v{after}</span>
      </div>
      {change.fields.map(f=><div className="version-field" key={f.label} onContextMenu={e=>menuFor(e,[
        {label:'复制基准'+f.label,icon:Copy,disabled:!f.before?.length,action:()=>copyText(fieldText(f.before))},
        {label:'复制目标'+f.label,icon:Copy,disabled:!f.after?.length,action:()=>copyText(fieldText(f.after))},
        {label:'收起此项',separator:true,icon:ChevronDown,action:toggle},bulk,
      ])}>
        <span className="version-label">{f.label}</span>
        <div className="version-old" data-version={'v'+before}>
          <Value value={f.before} other={f.after} old/>
        </div>
        <div className="version-new" data-version={'v'+after}>
          <Value value={f.after} other={f.before}/>
        </div>
      </div>)}
    </div>}
  </section>
}

function ChangeList({before,after,children}: {
  before:Snapshot;after:Snapshot;children:(changes:Change[], pick:(key:string)=>void)=>ReactNode
}) {
  const all = compareSnapshots(before,after)
  const [filter, setFilter] = useState<'全部'|Change['area']>('全部')
  const [opened, setOpened] = useState(() => new Set(all.slice(0,1).map(c=>c.key)))
  function choose(area:typeof filter) {
    setFilter(area)
    setOpened(new Set(all.filter(row=>area==='全部' || row.area===area).slice(0,1).map(c=>c.key)))
  }
  const shown=all.filter(c=>filter==='全部'||c.area===filter)
  const expanded=shown.every(c=>opened.has(c.key))
  const bulk:ContextAction={
    label:expanded?'收起全部差异':'展开全部差异',icon:expanded?ChevronsDownUp:ChevronsUpDown,
    action:()=>setOpened(new Set(expanded?[]:shown.map(c=>c.key))),
  }
  function pick(key:string) {
    setFilter('全部')
    setOpened(new Set([key]))
    requestAnimationFrame(()=>{
      const target=document.getElementById('version-change-'+key)
      target?.scrollIntoView({block:'start'})
      target?.focus({preventScroll:true})
    })
  }
  const cards = children(all,pick)
  if (!all.length) return <>{cards}<div className="mod-empty">两版配置相同，未发现差异。</div></>
  return <>
    {cards}
    <div className="version-filters">
      {(['全部','Worker','派发关系','工作流'] as const).map(area=>{
        const n=all.filter(c=>area==='全部'||c.area===area).length
        return n>0 && <button key={area} aria-pressed={filter===area} onClick={()=>choose(area)}>
          {area}<small>{n}</small>
        </button>
      })}
      <span className="spacer"/>
      <IconButton icon={expanded?ChevronsDownUp:ChevronsUpDown} label={expanded?'收起全部差异':'展开全部差异'}
        onClick={bulk.action}/>
    </div>
    {shown.map(change=><ChangeRow key={change.key} change={change} bulk={bulk}
      before={before.version} after={after.version} opened={opened.has(change.key)} toggle={()=>{
        const next=new Set(opened)
        if(next.has(change.key)) next.delete(change.key)
        else next.add(change.key)
        setOpened(next)
      }}/>)}
  </>
}

function exportChanges(before:Snapshot,after:Snapshot) {
  const origin = (s:Snapshot)=>({
    workflowId:s.workflowId, revisionId:s.revisionId, previousVersion:s.previousVersion,
    previousRevisionId:s.previousRevisionId, at:s.at, server:s.server,
  })
  const report={...changeSet(before,after),source:'local-comparison',provenance:{before:origin(before),after:origin(after)}}
  const blob = new Blob([JSON.stringify(report, null, 2)], {type:'application/json'})
  const link=document.createElement('a')
  link.download=after.flow.id+'-'+before.version+'-'+after.version+'.json'
  link.href=URL.createObjectURL(blob)
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),2000)
}

export function VersionComparison({versions,heading,tabs,showStats,runs,track}:Props) {
  const current = versions.at(-1)!
  const [saved,save] = usePreference('compare.'+current.flow.id+'.pair', {head:'', keys:[] as string[]})
  const chosen = saved.head === current.version
    ? versions.filter(v=>saved.keys.includes(v.version)).sort((a,b)=>saved.keys.indexOf(a.version)-saved.keys.indexOf(b.version))
    : []
  const [before,after]=chosen.length===2 ? chosen : versions.slice(-2)
  const origin={runs,track,renamed:before.flow.name!==after?.flow.name,swap}
  function setPair(pair:Snapshot[]) {
    save({head:current.version,keys:pair.map(v=>v.version)})
  }
  function swap() { setPair([after,before]) }
  const header=<>
    {heading(<IconButton icon={Download} label="导出版本差异" disabled={!after}
      onClick={()=>exportChanges(before,after)}/>)}
    <div className="mod-rail cmp-rail">
      {tabs}<span className="spacer"/>
      {after && before.sample && after.sample && <button className="mod-button"
        aria-label="比较这两版趋势" onClick={()=>showStats(before,after)}>
        <TrendingUp size={16}/><span>比较趋势</span>
      </button>}
    </div>
  </>
  const content = <div className="mod-body version-diff">
    {!after ? <div className="mod-empty" onContextMenu={e=>menuFor(e,snapshotActions(before))}>
      <History size={26}/>
      <p>当前只有 v{before.version}，还没有可比较的版本。</p>
      <VersionRuns runs={runs} version={before.version} track={track}/>
      <p>调整编排或保存引用的 Worker 后，会自动保留新版本。</p>
      <p>本地预演不计入真实评测，也不替代正式验收。</p>
    </div> : <ChangeList key={before.version+'_'+after.version} before={before} after={after}>
      {(selected,pick)=><>
      <div className="version-pair">
        <VersionSelector {...origin} versions={versions} snapshot={before} changes={selected} pick={pick} baseline
          choose={v=>v===after?swap():setPair([v,after])}/>
        <IconButton icon={ArrowLeftRight} label="对调版本" className="version-swap" onClick={swap}/>
        <VersionSelector {...origin} versions={versions} snapshot={after} changes={selected} pick={pick}
          choose={v=>v===before?swap():setPair([before,v])}/>
      </div>
      <div className="version-counts">
        {(['新增','修改','移除'] as const).map(type=>{
          const n=selected.filter(c=>c.type===type && c.area==='Worker').length
          const Mark=changeMarks[type]
          return n>0 && <span key={type}><Mark size={13}/>{type} {n} 个 Worker</span>
        })}
        {selected.some(c=>c.key==='hooks') && <span>工作流 Hooks 已调整</span>}
        {before.sample && after.sample && <span className="version-unsampled">配置差异仅说明改动，示例趋势不能代替真实评测。</span>}
        {(!before.sample || !after.sample) && <span className="version-unsampled">
          {runs.some(r=>r.workflowVersion && [before,after].some(v=>v.version===r.workflowVersion&&!v.sample))
            ? '本地运行未计入评测统计' : '本地版本暂无统计样本'}
        </span>}
      </div>
      </>}
    </ChangeList>}
  </div>
  return <Workspace header={header} panels={[{id:'versions',content}]}/>
}

