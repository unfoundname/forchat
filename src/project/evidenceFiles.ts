import { fileBlob, type FileItem } from '../files/files'
import type { DeliveryRow, DeliveryValue } from './deliveryRows'

// Only hashes live in memory while this view is open. A missing digest is
// unverified, including when the browser cannot access the local blob store.
export type Fingerprints=Map<string,string|null>

export async function fingerprints(files:FileItem[],signal:AbortSignal) {
  const results:Fingerprints=new Map()
  // Bound peak memory when four versions all have large uploads.
  for(const file of files) {
    if(signal.aborted)break
    if(results.has(file.id))continue
    try {
      const blob=await fileBlob(file)
      const digest=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer())
      results.set(file.id,Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,'0')).join(''))
    } catch {
      results.set(file.id,null)
    }
  }
  return results
}

type Entry={file:FileItem;hash?:string|null;ordinal?:number}
type Group={first:Entry;members:(Entry|undefined)[];conflicts:Set<number>}

function entries(files:FileItem[],hashes:Fingerprints) {
  const counts=new Map<string,number>()
  const seen=new Map<string,number>()
  for(const file of files)counts.set(file.name,(counts.get(file.name)??0)+1)
  return files.map(file=>{
    const index=(seen.get(file.name)??0)+1
    seen.set(file.name,index)
    return {file,hash:hashes.get(file.id),ordinal:counts.get(file.name)!>1?index:undefined}
  })
}

// Pair one column at a time. Match unchanged copies before looking for edits,
// so two same-named files swapping places never produce two spurious changes.
function join(groups:Group[],files:Entry[],column:number,total:number) {
  const free=new Set(files)
  function pair(match:(first:Entry,next:Entry)=>boolean) {
    for(const group of groups) {
      if(group.members[column])continue
      const item=files.find(file=>free.has(file)&&match(group.first,file))
      if(!item)continue
      group.members[column]=item
      free.delete(item)
    }
  }
  const sameName=(a:Entry,b:Entry)=>a.file.name===b.file.name
  const equal=(a:Entry,b:Entry)=>!!a.hash&&a.hash===b.hash
  pair((a,b)=>sameName(a,b)&&a.file.id===b.file.id)
  pair((a,b)=>sameName(a,b)&&equal(a,b))
  // Only infer a rename from a unique match, never from size or position.
  const remaining=groups.filter(g=>!g.members[column])
  const incoming=[...free]
  pair((a,b)=>equal(a,b)&&remaining.filter(g=>equal(g.first,b)).length===1&&incoming.filter(f=>equal(a,f)).length===1&&
    !remaining.some(g=>sameName(g.first,b))&&!incoming.some(f=>sameName(a,f)))
  const ambiguous=new Set<string>()
  for(const group of groups) {
    if(group.members[column])continue
    const candidates=[...free].filter(file=>sameName(group.first,file))
    if(!candidates.length)continue
    if(candidates.length>1||groups.some(g=>g!==group&&!g.members[column]&&sameName(g.first,group.first))) {
      ambiguous.add(group.first.file.name)
    }
  }
  for(const group of groups)if(!group.members[column]&&ambiguous.has(group.first.file.name))group.conflicts.add(column)
  pair(sameName)
  for(const item of free) {
    const members=Array<Entry|undefined>(total).fill(undefined)
    members[column]=item
    groups.push({first:item,members,conflicts:new Set(ambiguous.has(item.file.name)?[column]:[])})
  }
}

export function evidenceRows(row:DeliveryRow,hashes:Fingerprints):DeliveryRow[] {
  const groups:Group[]=[]
  row.cells.forEach((cell,i)=>join(groups,entries(cell?.files??[],hashes),i,row.cells.length))
  const loading=groups.some(g=>g.members.some(item=>item&&item.hash===undefined))
  return groups.map(({first,members,conflicts})=>{
    const base=members[0]
    const changes:DeliveryRow['changes']=members.map((item,i)=>{
      if(!i||conflicts.has(i)||loading)return
      if(!base)return item?'新增':undefined
      if(!item)return '移除'
      if(!item.hash||!base.hash)return
      return item.hash!==base.hash?'修改':item.file.name!==base.file.name?'改名':undefined
    })
    const cells=members.map((item,i):DeliveryValue|undefined=>{
      if(!item)return
      const state=loading?'核对中':!item.hash?'无法读取':conflicts.has(i)?'重名待核对':
        i&&base&&!base.hash?'基准待核对':i&&base&&!changes[i]?'内容相同':undefined
      return {text:item.file.name,files:[item.file],evidence:{state,ordinal:item.ordinal}}
    })
    return {id:row.id+first.file.id,label:row.label,cells,changes,
      unverified:loading||!!conflicts.size||members.some(item=>item&&!item.hash)}
  })
}
