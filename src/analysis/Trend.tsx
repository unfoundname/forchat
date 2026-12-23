import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { ClipboardList } from 'lucide-react'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import './trend.css'

interface Props {
  actions?:ContextAction[]
  series: { name: string; values: number[] }[]
  labels: string[]
  format: (value: number) => string
  unit: string
  percent: boolean
}

const colors = ['var(--ink)', 'var(--secondary)', 'var(--muted)', 'var(--wire-active)']
const strokes = [undefined, '7 5', '1 5', '8 4 1 4']
const measure = (label:string) => Array.from(label).reduce((w,ch) => w + (ch.charCodeAt(0) > 255 ? 12 : 7),0)

// Prefer round intervals, but keep a narrow success-rate range readable.
function scale(series: Props['series'], height:number, percent:boolean, unit:string) {
  const values = series.flatMap(item => item.values)
  const min = values.length ? Math.min(...values) : 0
  const max = values.length ? Math.max(...values) : 0
  const pad = min === max ? (percent ? .5 : Math.max(.5, max * .08)) : (max-min)*.05
  const low = Math.max(0, min-pad)
  const high = Math.min(percent ? 100 : Infinity, max+pad)
  const target = Math.max(3,Math.min(6, Math.round((height-35)/50)))
  const estimate = (high-low)/target
  const power = 10 ** Math.floor(Math.log10(estimate))
  const options = [1,2,2.5,5,10].map(multiplier => {
    const step = power * multiplier
    const start = Math.floor(low / step) * step
    const last = Math.min(percent ? 100 : Infinity, Math.ceil(high / step) * step)
    const count = Math.round((last-start)/step)
    const penalty = Math.abs(count-target) + (count > target+1 ? 3 : 0)
    return { start, last, step, count, penalty }
  })
  const { start,last,step,count } = options.sort((a,b) => a.penalty-b.penalty)[0]
  const divisor = unit === 'Token' && last >= 10000 ? 10000 : 1
  const decimals = Math.max(0,-Math.floor(Math.log10(step/divisor))) + 1
  const formatter = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:Math.min(12,decimals)})
  const suffix = percent ? '%' : unit === 'Token' ? (divisor > 1 ? ' 万 Token' : ' Token') : unit
  const ticks = Array.from({length:count+1},(_,i) => {
    const value = i === count ? last : start + i*step
    return {value, text:formatter.format(value/divisor) + suffix}
  })
  return {ticks,start,last}
}

function Dot({index,x,y,r}: {index:number; x:number; y:number; r:number}) {
  const props = {stroke:colors[index], fill:'var(--paper)', strokeWidth:r>3 ? 2.2 : 1.5}
  if (index === 1) return <rect {...props} x={x-r} y={y-r} width={2*r} height={2*r} rx=".5"/>
  if (index === 2) return <path {...props} d={`M${x} ${y-r*1.25}l${r*1.25} ${r*1.25}-${r*1.25} ${r*1.25}-${r*1.25}-${r*1.25}Z`}/>
  if (index === 3) return <path {...props} d={`M${x} ${y-r*1.2}l${r*1.15} ${r*2}h-${r*2.3}Z`}/>
  return <circle {...props} cx={x} cy={y} r={r}/>
}

export function Trend({series, labels, format, unit, percent, actions=[]}:Props) {
  const ref = useRef<HTMLDivElement>(null)
  const [{width,height},setSize] = useState({width:0,height:0})
  const [cursor,setCursor] = useState<{day:number; y?:number}>()
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const {width,height} = entry.contentRect
      if (width && height) setSize({width,height})
    })
    observer.observe(ref.current!)
    return () => observer.disconnect()
  },[])
  const {ticks,start,last} = useMemo(() => scale(series,height,percent,unit),[series,height,percent,unit])
  const end = labels.length-1
  const dateWidth = Math.max(24,...labels.map(measure))
  const left = Math.max(dateWidth/2, ...ticks.map(t => measure(t.text))) + 10
  const right = width - dateWidth/2 - 5
  const top = 14, bottom = height - 31
  const x = (day:number) => left + (right-left) * day / Math.max(1,end)
  const y = (v:number) => bottom - (bottom-top)*(v-start)/(last-start)
  const sections = Math.max(1,Math.min(end,Math.floor((right-left)/Math.max(67,dateWidth+21))))
  const days = Array.from({length:sections+1},(_,i)=>Math.round(end*i/sections))
  const day = Math.min(end,cursor?.day ?? end)
  const points = series.map(s => y(s.values[day]))
  const closest = cursor?.y === undefined ? points[0] :
    points.reduce((a,b) => Math.abs(a-cursor.y!) <= Math.abs(b-cursor.y!) ? a : b, points[0])
  const tipWidth = Math.min(255,Math.max(225,width*.32),width-8)
  const tipLeft = x(day) + tipWidth + 20 <= width ? x(day)+14 : Math.max(4,x(day)-14-tipWidth)

  function point(e:PointerEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect()
    const position = Math.round((e.clientX-rect.left-left)/(right-left)*end)
    setCursor({day:Math.max(0,Math.min(end,position)),y:e.clientY-rect.top})
  }
  function press(e:KeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Escape') {
      setCursor(undefined)
      e.stopPropagation()
      e.currentTarget.blur()
      return
    }
    const steps:Record<string,number> = {ArrowLeft:day-1,ArrowRight:day+1,ArrowUp:day+1,ArrowDown:day-1,Home:0,End:end}
    if (!(e.key in steps)) return
    e.preventDefault()
    setCursor({day:Math.max(0,Math.min(end,steps[e.key]))})
  }

  return <div ref={ref} className="analysis-trend" tabIndex={0} role="slider"
    aria-label="按日期查看趋势" aria-valuemin={1} aria-valuemax={labels.length} aria-valuenow={day+1}
    aria-valuetext={[labels[day],...series.map(s => s.name+' '+format(s.values[day]))].join('，')}
    onContextMenu={e=>{
      const values=[labels[day],...series.map(s=>s.name+' '+format(s.values[day]))]
      setCursor(undefined)
      menuFor(e,[
        {label:'复制当日数据',icon:ClipboardList,action:()=>copyText(values.join('\t'))},
        ...actions,
      ])
    }}
    onPointerDown={e=>{e.currentTarget.focus({preventScroll:true});point(e)}}
    onPointerMove={point} onPointerLeave={e=>{if(e.pointerType === 'mouse') setCursor(undefined)}}
    onPointerCancel={()=>setCursor(undefined)}
    onFocus={e=>{if(e.currentTarget.matches(':focus-visible'))setCursor({day:end})}}
    onBlur={()=>setCursor(undefined)} onKeyDown={press}>
    {width>0 && end>=0 && <svg className="trend-plot" width={width} height={height} aria-hidden="true">
      {ticks.map(({value,text},i) => <g key={i}>
        <text x={left-11} y={y(value)} dy=".34em" textAnchor="end">{text}</text>
        <line className="trend-grid" x1={left} x2={right} y1={y(value)} y2={y(value)}/>
      </g>)}
      {days.map((i,j) => <text key={j} x={x(i)} y={height-7} textAnchor="middle"
        className={cursor && i===day ? 'trend-current' : undefined}>{labels[i]}</text>)}
      {series.map(({values},k) => <g key={k}>
        <polyline stroke={colors[k]} strokeDasharray={strokes[k]} strokeWidth={k ? 1.85 : 2.15}
          points={values.map((v,i)=>x(i)+','+y(v)).join(' ')}/>
        {values.map((v,i)=>(i===end || i===0 || (end<15 && x(1)-x(0)>38)) &&
          <Dot key={i} x={x(i)} y={y(v)} index={k} r={2.5}/>)}
      </g>).reverse()}
      {cursor && <g className="trend-guide">
        <line x1={x(day)} x2={x(day)} y1={top} y2={bottom}/>
        <line x1={left} x2={right} y1={closest} y2={closest}/>
        {points.map((value,i)=><Dot key={i} index={i} x={x(day)} y={value} r={4.1}/>)}
      </g>}
    </svg>}
    {cursor && <div className="trend-tip" aria-hidden="true"
      style={{width:tipWidth,left:tipLeft,...(closest>height/2?{top:4}:{bottom:30})}}>
      <b>{labels[day]}</b>
      {series.map((s,i) => <div className="trend-reading" key={i}>
        <svg width="23" height="12"><line x1="0" x2="23" y1="6" y2="6"
          stroke={colors[i]} strokeWidth="1.6" strokeDasharray={strokes[i]}/>
          <Dot index={i} x={11} y={6} r={2.5}/>
        </svg>
        <span>{s.name}</span><strong>{format(s.values[day])}</strong>
      </div>)}
    </div>}
  </div>
}

