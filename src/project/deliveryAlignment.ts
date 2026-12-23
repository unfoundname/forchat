import type { Sample } from '../data/sessionSamples'
import type { DeliveryRow, DeliveryValue } from './deliveryRows'

type Column={id:string;parts:Sample['paragraphs']}
type Part={title:string;heading:string;text:string;code:number;paragraphIndex:number}
type Row={title:string;heading:string;codes:number[];cells:(DeliveryValue|undefined)[]}
type Pair={row:number;part:number}

// Keep a non-crossing subsequence of anchors so new sections can be inserted
// between their real neighbours even if another section was moved.
function ordered(pairs:Pair[]) {
  const tails:number[]=[]
  const prev=new Int32Array(pairs.length)
  for(let i=0;i<pairs.length;i++) {
    let lo=0,hi=tails.length
    while(lo<hi) {
      const mid=(lo+hi)>>>1
      if(pairs[tails[mid]].row<pairs[i].row)lo=mid+1
      else hi=mid
    }
    prev[i]=lo?tails[lo-1]:-1
    tails[lo]=i
  }
  const result:Pair[]=[]
  for(let i=tails.at(-1)??-1;i>=0;i=prev[i])result.push(pairs[i])
  return result.reverse()
}

// Work with integer identities for exact heading+body matches. Never allocate
// an edit table proportional to the number of characters in a paragraph.
function affinity(a:string,b:string) {
  const cap=Math.min(16,a.length,b.length)
  let start=0,end=0
  while(start<cap&&a[start]===b[start])start++
  while(end<cap&&a[a.length-1-end]===b[b.length-1-end])end++
  return start+end
}

function match(rows:Row[],parts:Part[]) {
  const mapping=new Int32Array(parts.length).fill(-1)
  const used=new Set<number>()
  const anchors:Pair[]=[]
  const rowIndex=new Map<number,number>()
  const count=new Map<number,number>()
  rows.forEach((row,i)=>{
    for(const code of row.codes)rowIndex.set(code,rowIndex.has(code)?-1:i)
  })
  for(const {code} of parts)count.set(code,(count.get(code)??0)+1)
  parts.forEach(({code},part)=>{
    const row=rowIndex.get(code)??-1
    if(row<0||count.get(code)!==1||used.has(row))return
    // An earlier candidate may have edited this row. If the new document
    // carries both texts, reserve the row for its original wording.
    const original=rows[row].codes[0]
    if(code!==original&&rowIndex.get(original)===row&&count.get(original)===1)return
    mapping[part]=row
    used.add(row)
    anchors.push({row,part})
  })

  // Unusually large gaps (e.g. a whole document of repeated headings) use
  // occurrence queues. Reserve exact matches before filling unmatched edits.
  function linear(r:number[],p:number[]) {
    // Peel shared ends before the queues. For a single insertion into a long
    // repeating sequence this avoids shifting every later identical occurrence.
    let start=0,end=Math.min(r.length,p.length)
    while(start<end&&rows[r[start]].codes.includes(parts[p[start]].code)) {
      mapping[p[start]]=r[start]
      start++
    }
    let suffix=0
    while(start+suffix<end&&rows[r[r.length-1-suffix]].codes.includes(parts[p[p.length-1-suffix]].code)) {
      mapping[p[p.length-1-suffix]]=r[r.length-1-suffix]
      suffix++
    }
    if(start+suffix===end)return
    r=r.slice(start,r.length-suffix)
    p=p.slice(start,p.length-suffix)
    function pair(byText:boolean) {
      const buckets=new Map<number|string,number[]>()
      for(let i=r.length-1;i>=0;i--) {
        const row=r[i]
        if(used.has(row))continue
        for(const key of byText?rows[row].codes:[rows[row].heading]) {
          if(!buckets.has(key))buckets.set(key,[])
          buckets.get(key)!.push(row)
        }
      }
      for(const part of p) {
        if(mapping[part]!==-1)continue
        const indices=buckets.get(byText?parts[part].code:parts[part].heading)
        while(indices?.length) {
          const row=indices.pop()!
          if(used.has(row))continue
          mapping[part]=row
          used.add(row)
          break
        }
      }
    }
    pair(true)
    pair(false)
  }

  // For ordinary gaps optimize lexicographically: retain exact text first,
  // then maximize matching headings, then prefer nearby context and wording.
  let budget=160_000
  function gap(r:number[],p:number[]) {
    if(!r.length||!p.length)return
    const size=r.length*p.length
    if(size>budget){linear(r,p);return}
    budget-=size
    const n=Math.min(r.length,p.length)
    const headingWeight=1+48*n
    const exactWeight=(headingWeight+48)*n+1
    const choice=new Uint8Array(size)
    const score=new Float64Array(p.length+1)
    for(let i=r.length-1;i>=0;i--) {
      let diagonal=0
      const row=rows[r[i]]
      for(let j=p.length-1;j>=0;j--) {
        const part=parts[p[j]]
        const below=score[j],next=score[j+1]
        const offset=i*p.length+j
        let best=Math.max(below,next)
        choice[offset]=below>=next?1:2
        if(row.heading===part.heading) {
          let value=diagonal+headingWeight
          if(row.codes.includes(part.code))value+=exactWeight
          else value+=Math.max(...row.cells.map(cell=>cell?affinity(cell.text,part.text):0))
          for(const d of [-1,1]) {
            const near=rows[r[i]+d],other=parts[p[j]+d]
            if(near&&other&&near.heading===other.heading)value+=near.codes.includes(other.code)?8:4
          }
          if(value>=best){choice[offset]=3;best=value}
        }
        diagonal=below
        score[j]=best
      }
    }
    let i=0,j=0
    while(i<r.length&&j<p.length) {
      const direction=choice[i*p.length+j]
      if(direction===3){mapping[p[j]]=r[i];used.add(r[i])}
      if(direction!==2)i++
      if(direction!==1)j++
    }
  }
  let a=0,b=0
  for(const {row,part} of [...ordered(anchors),{row:rows.length,part:parts.length}]) {
    const r:number[]=[],p:number[]=[]
    for(;a<row;a++)if(!used.has(a))r.push(a)
    for(;b<part;b++)if(mapping[b]===-1)p.push(b)
    gap(r,p)
    a=row+1
    b=part+1
  }
  return mapping
}

export function alignSections(columns:Column[]):DeliveryRow[] {
  let rows:Row[]=[]
  const identities=new Map<string,Map<string,number>>()
  let serial=0
  // Retain baseline order. Incorporating the most complete remaining draft first
  // keeps the row identities independent of how the non-baseline tabs are sorted.
  const order=columns.map(({id,parts},col)=>({id,parts,col}))
    .sort((a,b)=>Number(b.col===0)-Number(a.col===0)||b.parts.length-a.parts.length||a.id.localeCompare(b.id))
  for(const {parts:source,col} of order) {
    if(!source.length)continue
    const parts=source.map(({title,text},paragraphIndex)=>{
      const heading=title.trim()
      if(!identities.has(heading))identities.set(heading,new Map())
      const bodies=identities.get(heading)!
      if(!bodies.has(text))bodies.set(text,++serial)
      return {title,heading,text,paragraphIndex,code:bodies.get(text)!}
    })
    const links=match(rows,parts)
    const result:Row[]=[]
    let cursor=0
    for(const part of parts) {
      const index=links[part.paragraphIndex]
      let row:Row
      if(index===-1) {
        row={title:part.title,heading:part.heading,codes:[],cells:Array(columns.length).fill(undefined)}
        result.push(row)
      } else {
        while(cursor<=index)result.push(rows[cursor++])
        row=rows[index]
      }
      row.cells[col]={text:part.text,paragraphIndex:part.paragraphIndex}
      if(!row.codes.includes(part.code))row.codes.push(part.code)
    }
    while(cursor<rows.length)result.push(rows[cursor++])
    rows=result
  }
  const counts=new Map<string,number>()
  return rows.map(({title,heading,cells})=>{
    const ordinal=(counts.get(heading)??0)+1
    counts.set(heading,ordinal)
    const baseline=cells[0]
    const changes:DeliveryRow['changes']=cells.map((cell,i)=>i===0?undefined:!baseline?(cell?'新增':undefined):
      !cell?'移除':baseline.text!==cell.text?'修改':undefined)
    return {id:JSON.stringify(['paragraph',heading])+ordinal,label:ordinal===1?title:title+' · '+ordinal,cells,changes}
  })
}
