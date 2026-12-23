import {useMemo,useState} from 'react'
import {count,money,ratio,type Ledger} from './records'

const hours=Array.from({length:24},(_,i)=>String(i).padStart(2,'0'))

export function Heatmap({data}:{data:Ledger}){
  const [metric,show]=useState<'input'|'hitRate'>('input')
  const [point,pick]=useState('')
  const cells=useMemo(()=>new Map(data.hours?.map(c=>[c.hour,c.usage])),[data.hours])
  if(!data.hours?.length)return null
  const peak=data.hours.reduce((n,v)=>Math.max(n,v.usage.input),1)
  const current=cells.has(point)?point:data.hours.at(-1)!.hour
  const record=cells.get(current)!
  const dates=data.days.map(d=>d.date)
  return <section className="obs-heat" aria-label="每小时用量">
    <header className="obs-line">
      <h3>用量热力图</h3><div className="spacer"/>
      <div className="switcher" role="group" aria-label="热力图指标">
        <button aria-pressed={metric==='input'} onClick={()=>show('input')}>输入量</button>
        <button aria-pressed={metric==='hitRate'} onClick={()=>show('hitRate')}>缓存命中率</button>
      </div>
    </header>
    <div className="obs-heat-readout">
      <span title="北京时间">{current.replace('T',' ')}:00</span>
      <span>输入 <b>{count(record.input)}</b></span><span>命中率 <b>{ratio(record.hitRate)}</b></span>
      <b>{money(record,true)}</b>
    </div>
    <div className="obs-heat-scroll" data-scroll>
      <div className="obs-heat-grid" onKeyDown={e=>{
        const el=e.target as HTMLElement
        if(!el.matches('button'))return
        const step:Record<string,number>={ArrowUp:-24,ArrowDown:24,ArrowLeft:-1,ArrowRight:1}
        if(!Object.hasOwn(step,e.key))return
        e.preventDefault()
        const nodes=[...e.currentTarget.querySelectorAll('button')]
        let next=nodes.indexOf(el as HTMLButtonElement)+step[e.key]
        while(nodes[next]?.disabled)next+=step[e.key]
        nodes[next]?.focus()
      }}>
        <div className="obs-hours"><small>北京时间</small>{hours.map((h,i)=><small key={h}>{i%3===0?h:''}</small>)}</div>
        {dates.map(day=><div key={day} className="obs-hours">
          <time dateTime={day} title={day}>{data.period==='all'?day.slice(2).replaceAll('-','/'):day.slice(5).replace('-','/')}</time>
          {hours.map(h=>{
            const key=day+'T'+h,cell=cells.get(key)
            const value=cell&&cell.requests?cell[metric]:null
            const fraction=value==null?null:metric==='hitRate'?value:Math.sqrt(value/peak)
            const level=fraction==null?0:Math.min(5,1+Math.floor(fraction*5))
            const label=day+' '+h+':00　'+(!cell?'没有记录':'输入 '+count(cell.input)+'　缓存命中率 '+ratio(cell.hitRate)+'　'+money(cell,true))
            return <button type="button" key={key} title={label} aria-label={label}
              data-level={level} aria-pressed={key===current} disabled={!cell} tabIndex={key===current?0:-1}
              onFocus={()=>pick(key)} onPointerEnter={()=>{if(cell)pick(key)}} onClick={()=>pick(key)}/>
          })}
        </div>)}
      </div>
    </div>
    <div className="obs-scale"><span>无数据</span><i data-level="0"/><span>{metric==='input'?'少':'0%'}</span>
      {[1,2,3,4,5].map(level=><i key={level} data-level={level}/>)}<span>{metric==='input'?count(peak):'100%'}</span></div>
  </section>
}
