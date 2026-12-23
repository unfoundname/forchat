import type {Raw} from '../types'

export interface Version {
  kind:string
  title:string
  identity:string
  branch:string
  runId?:string
  parentRunId?:string
  versionNumber?:number
  snapshotSha256?:string
  reviewerId?:string
  report?:Raw
  artifacts:Raw[]
  summary:string
  acceptedAt?:number
  canPreview?:boolean
  preview?:Raw
}
export type AcceptedVersion=Version & {kind:'accepted';runId:string;versionNumber:number;snapshotSha256:string}
export type VersionList={configured:boolean;versions:Version[];accepted:AcceptedVersion[]}

export const object=(value:unknown):value is Raw=>!!value&&typeof value==='object'&&!Array.isArray(value)
export const records=(value:unknown):Raw[]=>Array.isArray(value)?value.filter(object):[]
export const string=(value:unknown)=>typeof value==='string'?value:''
export const strings=(value:unknown):string[]=>Array.isArray(value)?value.filter(item=>typeof item==='string'):[]
export const ordinal=(value:unknown)=>typeof value==='number'&&value>0&&Number.isSafeInteger(value)?value:undefined
export const digest=(value:unknown)=>typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value)?value.toLowerCase():undefined
const identity=(value:unknown)=>typeof value==='string'&&/^[a-zA-Z0-9_-]+$/.test(value)?value:undefined

export function isAccepted(v:Version):v is AcceptedVersion {
  return v.kind==='accepted'&&!!v.runId&&!!v.versionNumber&&!!v.snapshotSha256
}

// The server also lists Git commits and registered preview candidates. A
// matching runId or role=delivered on those does not make an accepted snapshot.
export function readVersions(payload:unknown):VersionList {
  if(!object(payload)||!Array.isArray(payload.versions))throw Error('服务端未返回项目版本列表。')
  const ids=new Set<string>()
  const versions=payload.versions.map(item=>{
    if(!object(item))throw Error('服务端返回的版本记录无效。')
    const kind=string(item.kind)||'git'
    const runId=identity(item.runId)
    const id=kind==='accepted'?runId:identity(item.commit)
    if(!id||ids.has(id))throw Error('版本标识缺失或重复，无法核对来源。')
    ids.add(id)
    const version:Version={
      identity:id,kind,runId,title:string(item.title)||id,branch:string(item.branch),
      versionNumber:ordinal(item.versionNumber),parentRunId:identity(item.parentRunId),
      snapshotSha256:digest(item.snapshotSha256),reviewerId:string(item.reviewerId)||undefined,
      report:object(item.report)?item.report:undefined,artifacts:records(item.artifacts),
      summary:string(item.summary)||string(object(item.report)?item.report.summary:undefined),
      acceptedAt:typeof item.acceptedAt==='number'?item.acceptedAt:undefined,
      canPreview:item.canPreview===true,preview:object(item.preview)?item.preview:undefined,
    }
    if(kind==='accepted'&&(!isAccepted(version)||item.commit!=null&&item.commit!==id||
      item.parentRunId!=null&&!version.parentRunId))throw Error('已验快照信息不完整，请稍后重试。')
    return version
  })
  return {configured:payload.configured!==false,versions,accepted:versions.filter(isAccepted)}
}

type Field={text:string;file?:Raw;sha?:string}
function fields(v:Version) {
  const map=new Map<string,{label:string;value:Field}>()
  const indices=new Map<string,number>()
  function add(group:string,title:string,value:Field) {
    const key=JSON.stringify([group,title])
    const order=(indices.get(key)??0)+1
    indices.set(key,order)
    map.set(key+order,{label:title+(order>1?' · '+order:''),value})
  }
  if(v.summary)add('meta','版本摘要',{text:v.summary})
  if(v.parentRunId)add('meta','起始版本',{text:v.parentRunId})
  if(v.snapshotSha256)add('meta','快照 SHA-256',{text:v.snapshotSha256})
  if(v.reviewerId)add('meta','验收实例',{text:v.reviewerId})
  for(const check of records(v.report?.checks)) {
    const status=string(check.status)
    add('check',string(check.name)||'检查项',{text:[Object.hasOwn(checkLabels,status)?checkLabels[status]:status,
      string(check.detail)].filter(Boolean).join(' · ')})
  }
  for(const file of v.artifacts) {
    add('file',string(file.path)||string(file.name)||'未命名文件',{text:string(file.name),file,sha:digest(file.sha256)})
  }
  return map
}
export const checkLabels:Record<string,string>={pass:'通过',fail:'失败',skipped:'已跳过',info:'说明'}

// A matching name alone cannot establish file equality. Git preview assets
// have no digest in the current API, so their content remains unverified.
export function compareVersions(chosen:Version[]) {
  const columns=chosen.map(fields)
  const labels=new Map<string,string>()
  for(const col of columns)for(const [key,field] of col)labels.set(key,field.label)
  return Array.from(labels,([id,label])=>{
    const cells=columns.map(column=>column.get(id)?.value)
    const base=cells[0]
    const changes=cells.map((item,i)=>{
      if(!i)return ''
      if(!base)return item?'新增':''
      if(!item)return '移除'
      if(base.file)return !item.sha||!base.sha?'待核对':base.sha===item.sha?'':'修改'
      return base.text===item.text?'':'修改'
    })
    return {id,label,cells,changes}
  })
}
