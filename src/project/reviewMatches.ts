import type { DeliveryRow } from './deliveryRows'
import { textHunks, type TextHunk } from './textHunks'

export type ReviewRow=DeliveryRow & {edits:TextHunk[][]}
export type Match={row:number;col:number;edit?:number;occurrence?:number}

// Keep different words separate. One unchanged character inside a rewritten
// word should not produce two keyboard stops for a single spelling change.
export function wordChanges(a:string,b:string) {
  const list:TextHunk[]=[]
  for(const h of textHunks(a,b)) {
    const last=list.at(-1)
    if(last&&h.aStart-last.aEnd<=2&&/^[\p{L}\p{M}]+$/u.test(a.slice(last.aEnd,h.aStart))) {
      last.aEnd=h.aEnd;last.bEnd=h.bEnd
    } else list.push({...h})
  }
  return list
}

export function withChanges(row:DeliveryRow):ReviewRow {
  const base=row.cells[0]
  const edits=row.cells.map((value,i)=>{
    if(!base||!value||base.files||value.files||base.prototype||value.prototype||row.changes[i]!=='修改')return []
    return wordChanges(base.text,value.text)
  })
  return {...row,edits}
}

export function reviewMatches(rows:ReviewRow[],query:string) {
  const hits:Match[]=[]
  rows.forEach((row,i)=>{
    if(!query) {
      row.changes.forEach((change,col)=>{
        if(!change)return
        const edits=row.edits[col]
        if(edits.length)edits.forEach((_,edit)=>hits.push({row:i,col,edit}))
        else hits.push({row:i,col})
      })
      return
    }
    // The heading is shared across the row. Actual text occurrences are
    // independent, even when several columns contain the same sentence.
    if(row.label.toLowerCase().includes(query))hits.push({row:i,col:-1})
    row.cells.forEach((cell,col)=>{
      if(!cell)return
      const lower=cell.text.toLowerCase()
      let occurrence=0
      for(let at=lower.indexOf(query);at!==-1;at=lower.indexOf(query,at+query.length))
        hits.push({row:i,col,occurrence:occurrence++})
    })
  })
  return hits
}

export function matchIndex(hits:Match[],match?:Match) {
  return match?hits.findIndex(hit=>hit.row===match.row&&hit.col===match.col&&
    hit.edit===match.edit&&hit.occurrence===match.occurrence):-1
}
