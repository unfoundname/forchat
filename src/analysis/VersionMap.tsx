import { useContext } from 'react'
import { SettingsContext } from '../shared/settings'
import { Copy, LocateFixed, Minus, Pencil, Plus } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Glyph } from '../shared/Glyph'
import { buildGraph, place, routes } from '../studio/designLayout'
import type { WorkflowSnapshot } from '../studio/versions'
import type { Change } from './versionDiff'

type Props = {
  snapshot:WorkflowSnapshot
  changes:Change[]
  pick:(key:string)=>void
}

export const changeMarks = { '新增':Plus, '修改':Pencil, '移除':Minus }

export function VersionMap({snapshot,changes,pick}:Props) {
  const {dots} = useContext(SettingsContext)
  const graph = buildGraph(snapshot.flow,snapshot.workers)
  const layout = place(graph.columns,{x:650,y:340})
  const byKey = new Map(changes.map(item=>[item.key,item]))
  const edges = routes(graph,layout,layout.points)
  const size = Math.min(9,78/graph.columns.length,70/Math.max(...graph.columns.map(c=>c.length)))+'%'
  return <div className="version-map" data-dots={dots} aria-label={'v'+snapshot.version+' 派发关系'} role="group">
    <svg className="version-lines" viewBox={`0 0 ${layout.width} ${layout.height}`} preserveAspectRatio="none" aria-hidden="true">
      {edges.map(({from,to,d})=>{
        const key='edge-'+JSON.stringify([from,to])
        return <path key={key} d={d} data-change={byKey.get(key)?.type} data-self={from===to || undefined} vectorEffect="non-scaling-stroke"/>
      })}
    </svg>
    {snapshot.workers.map(worker=>{
      const point=layout.points[worker.id]
      const change=byKey.get('worker-'+worker.id)
      const actions:ContextAction[]=[
        {label:'复制 Worker 名称',icon:Copy,action:()=>copyText(worker.name)},
        {label:'复制提示词',icon:Copy,disabled:!worker.prompt,action:()=>copyText(worker.prompt)},
      ]
      const style={ left:100*point.x/layout.width+'%', top:100*point.y/layout.height+'%',
        width:size }
      if (!change) return <span key={worker.id} className="version-point" style={style} title={worker.name}
        onContextMenu={e=>menuFor(e,actions)}>
        <Glyph glyph={worker.glyph}/>
      </span>
      const Mark=changeMarks[change.type]
      const title=change.type+' · '+worker.name
      return <button key={worker.id} className="version-point" style={style} title={title}
        onContextMenu={e=>menuFor(e,[
          {label:'定位变更',icon:LocateFixed,action:()=>pick(change.key)},...actions,
        ])}
        aria-label={'查看 v'+snapshot.version+' '+title} onClick={()=>pick(change.key)}>
        <Glyph glyph={worker.glyph}/><span><Mark size={10}/></span>
      </button>
    })}
  </div>
}

