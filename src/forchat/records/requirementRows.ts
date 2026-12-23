import type {Raw} from '../types'

export type Requirement={
  id:string;title:string;description:string;status:'confirmed'|'proposed'
  createdAt?:number;acceptance:string;runIds:string[]
  parentWork?:{runId:string;workerId:string;delivery:number}
  outlineDepth?:number;revisionOf?:string
  execution?:string
  source?:{sessionId:string;messageId:string;excerpt:string}
}
export type RequirementList={requirements:Requirement[];extraction:string;notice:string}
const object=(v:unknown):v is Raw=>!!v&&typeof v==='object'&&!Array.isArray(v)
const present=(s:unknown):s is string=>typeof s==='string'&&!!s.trim()
function invalid():never {throw Error('服务端返回的需求记录不完整，请稍后重试。')}

export function requirementRows(payload:unknown):RequirementList {
  if(!object(payload)||!Array.isArray(payload.requirements))return invalid()
  const seen=new Set<string>()
  const requirements=payload.requirements.map((row:unknown):Requirement=>{
    if(!object(row)||!present(row.id)||seen.has(row.id)||!present(row.title)||typeof row.description!=='string'||
       (row.status!=='confirmed'&&row.status!=='proposed')||!Array.isArray(row.runIds)||!row.runIds.every(present))return invalid()
    seen.add(row.id)
    const origin=row.source
    let source:Requirement['source']
    if(origin!=null) {
      if(!object(origin)||!present(origin.sessionId)||!present(origin.messageId)||typeof origin.excerpt!=='string')return invalid()
      source={sessionId:origin.sessionId,messageId:origin.messageId,excerpt:origin.excerpt}
    }
    const parent=row.parentWork
    const parentWork=object(parent)&&present(parent.runId)&&present(parent.workerId)&&
      typeof parent.delivery==='number'&&Number.isSafeInteger(parent.delivery)&&parent.delivery>0?
      {runId:parent.runId,workerId:parent.workerId,delivery:parent.delivery}:undefined
    return {id:row.id,title:row.title,description:row.description,status:row.status,source,parentWork,
      outlineDepth:typeof row.outlineDepth==='number'&&Number.isSafeInteger(row.outlineDepth)&&row.outlineDepth>0?row.outlineDepth:undefined,
      revisionOf:present(row.revisionOf)?row.revisionOf:undefined,execution:present(row.execution)?row.execution:undefined,
      acceptance:typeof row.acceptance==='string'?row.acceptance:'',runIds:[...new Set<string>(row.runIds)],
      createdAt:typeof row.createdAt==='number'?row.createdAt:undefined}
  })
  const job=object(payload.extraction)?payload.extraction:{}
  return {requirements,extraction:typeof job.status==='string'?job.status:'',notice:typeof job.error==='string'?job.error:''}
}
