import { useState } from 'react'
import { Search } from 'lucide-react'
import type { Worker } from '../data/runs'
import { Dialog } from '../shared/ui'
import { Glyph } from '../shared/Glyph'

export function Locator({workers, names, status, choose, dismiss}: {
  workers:Worker[]
  names:Map<string,string>
  status:(worker:Worker)=>string
  choose:(worker:Worker)=>void
  dismiss:()=>void
}) {
  const [term,setTerm] = useState('')
  const query = term.trim().toLowerCase()
  const label = (worker:Worker) => names.get(worker.id) ?? worker.name
  const matches = workers.filter(worker =>
    [label(worker),worker.task,worker.action,worker.error,status(worker),worker.id].some(s=>s?.toLowerCase().includes(query)))
  return <Dialog label="定位节点" className="node-locator" dismiss={dismiss}>
    <div className="search-input">
      <Search size={18}/>
      <input aria-label="查找 Worker 或需求" placeholder="查找 Worker、需求或执行状态" autoFocus
        value={term} onChange={e=>setTerm(e.target.value)}
        onKeyDown={e=>{if (e.key === 'Enter' && !e.nativeEvent.isComposing && matches.length) choose(matches[0])}}/>
    </div>
    <div className="search-results">
      {matches.map(worker => <button className="node-result" key={worker.id} onClick={()=>choose(worker)}>
        <Glyph glyph={worker.glyph}/><span className="truncate">{worker.task}</span>
        <small>{label(worker)}</small><span className="spacer"/><small>{status(worker)}</small>
      </button>)}
      {!matches.length && <p>这个任务中没有匹配的实例</p>}
    </div>
  </Dialog>
}

