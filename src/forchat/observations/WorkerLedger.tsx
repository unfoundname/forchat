import {Columns3} from 'lucide-react'
import {useState} from 'react'
import {usePreference} from '../../shared/preferences'
import {Menu} from '../../shared/ui'
import {usePanelGesture} from '../../workspace/usePanelDrag'
import {count,money,ratio,type Assignment} from './records'

const titles={name:'名称',id:'编号',requests:'笔数',tokens:'Token',rate:'命中率',cost:'费用'}
type Column=keyof typeof titles
const options=(Object.keys(titles) as Column[])
const adjustable=options.filter(k=>k!=='name'&&k!=='rate')
const limits:Record<Column,number>={name:104,id:90,requests:64,tokens:91,rate:78,cost:86}
type Widths=Partial<Record<Column,number>>
const clamp=(key:Column,n:number)=>Math.round(Math.min(540,Math.max(limits[key],n)))

export function WorkerLedger({workers,name,select}:{workers:Assignment[];name:(id:string)=>string;select:(id:string)=>void}){
  const [fields,choose]=usePreference<Column[]>('usage-columns',['requests','tokens','cost'])
  const [stored,save]=usePreference<Widths>('usage-widths',{})
  const [draft,resize]=useState<Widths>()
  const listen=usePanelGesture()
  const columns=options.filter(key=>key==='name'||key==='rate'||fields.includes(key))
  const widths=draft??stored
  const units=[...new Set(workers.flatMap(w=>Object.keys(w.usage.costs)))]
  const score=(w:Assignment)=>units.length===1?w.usage.costs[units[0]]??-1:w.usage.tokens
  const list=[...workers].sort((a,b)=>score(b)-score(a))
  const gridTemplateColumns=columns.map(key=>widths[key]?clamp(key,widths[key]!)+'px':
    'minmax('+limits[key]+'px,'+(key==='name'?'2fr':'1fr')+')').join(' ')
  const minWidth=columns.reduce((n,k)=>n+clamp(k,widths[k]??limits[k]),0)
  function width(key:Column,size?:number){
    const next={...stored}
    if(size==null)delete next[key]
    else next[key]=clamp(key,size)
    save(next)
  }
  return <section className="obs-block">
    <header className="obs-line"><h3>Worker 用量</h3><div className="spacer"/>
      <Menu multiple label="选择显示列" className="mod-button" choices={[
        ...adjustable.map(key=>({key,label:titles[key],selected:fields.includes(key),
          action:()=>choose(fields.includes(key)?fields.filter(k=>k!==key):[...fields,key])})),
        {key:'reset',label:'恢复默认列宽',action:()=>save({})},
      ]}><Columns3 size={15}/>显示列</Menu>
    </header>
    <div className="obs-ledger" data-scroll tabIndex={0} role="region" aria-label="Worker 用量">
      <div style={{minWidth}}>
        <div className="obs-bill-row obs-list-title" style={{gridTemplateColumns}}>
          {columns.map(key=><span key={key}>{titles[key]}
            <span role="separator" aria-label={'调整'+titles[key]+'列宽'} aria-orientation="vertical" tabIndex={0}
              className="obs-column" title="拖动调整列宽，双击还原"
              onDoubleClick={()=>width(key)} onKeyDown={e=>{
                if(!['ArrowLeft','ArrowRight','Home'].includes(e.key))return
                e.preventDefault()
                width(key,e.key==='Home'?undefined:e.currentTarget.parentElement!.offsetWidth+(e.key==='ArrowLeft'?-10:10))
              }}
              onPointerDown={e=>{
                if(e.button!==0||!e.isPrimary)return
                const start=e.clientX,initial=e.currentTarget.parentElement!.getBoundingClientRect().width
                let next=initial
                listen(e,move=>{next=clamp(key,initial+move.clientX-start);resize({...stored,[key]:next})},
                  commit=>{if(commit)width(key,next);resize(undefined)})
              }}/>
          </span>)}
        </div>
        {list.map(w=>{
          const label=name(w.id)
          const value={name:label,id:w.id,requests:count(w.usage.requests),tokens:count(w.usage.tokens),
            rate:ratio(w.usage.hitRate),cost:money(w.usage,true)}
          return <button type="button" className="obs-bill-row" key={w.id} data-instance={w.id}
            style={{gridTemplateColumns}} onClick={()=>select(w.id)} title={w.id+' · '+label}>
            {columns.map(k=><span key={k} data-col={k} className="truncate" title={value[k]}>{value[k]}</span>)}
          </button>
        })}
      </div>
    </div>
  </section>
}
