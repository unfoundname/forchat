import { sampleOf } from '../data/sessionSamples'
import { verdicts } from '../files/runFiles'
import type { FileItem } from '../files/files'
import type { ConversationStore } from '../session/model'
import { hasResult, runStage, type Version } from './versionModel'
import { evidenceRows, type Fingerprints } from './evidenceFiles'
import { alignSections } from './deliveryAlignment'

export type DeliveryMode='content'|'requirements'|'evidence'
export type DeliveryValue={
  text:string
  paragraphIndex?:number
  files?:FileItem[]
  evidence?:{state?:string;ordinal?:number}
  prototype?:boolean
}
type Data=Pick<ConversationStore,'inbox'|'filesFor'|'accepted'>
export type DeliveryRow={
  id:string
  label:string
  cells:(DeliveryValue|undefined)[]
  changes:('新增'|'移除'|'修改'|'改名'|undefined)[]
  unverified?:boolean
}

// Generic fields are stable keys. Document paragraphs are aligned separately.
function fields({run,session}:Version,store:Data,mode:DeliveryMode) {
  const sample=sampleOf(run)
  const rows=new Map<string,{label:string;value:DeliveryValue}>()
  const repeated=new Map<string,number>()
  function put(label:string,text:string|undefined,extra:Partial<DeliveryValue>={},group='') {
    if(text==null)return
    const key=JSON.stringify([group,label.trim()])
    const count=(repeated.get(key)??0)+1
    repeated.set(key,count)
    rows.set(key+count,{label:count===1?label:label+' · '+count,value:{text,...extra}})
  }
  if(mode==='content') {
    if(!hasResult(run)&&run.submittedAt!=null) {
      put('执行记录',run.error??'本次运行尚无可验收的交付内容。')
    } else if(sample?.paragraphs.length)return rows
    else if(sample) {
      put('交互预览',sample.artifactTitle,{prototype:true})
      put('交付说明',sample.reply)
    } else put('交付说明','本次运行未记录交付说明。')
  } else if(mode==='requirements') {
    const turn=store.inbox[session.id]?.find(t=>t.id===run.source?.messageId||t.runId===run.id||t.proposal?.runIds.includes(run.id))
    const root=run.workers.find(w=>!w.parent)
    const criteria=run.acceptance??turn?.proposal?.acceptance??root?.checks
    put('用户原话',turn?.proposal?.original??turn?.body??sample?.request)
    put('补充说明',sample?.clarification?.answer)
    put('引用来源',turn?.reference)
    put('已确认的执行要求',turn?.proposal?.requirements)
    put('下发给主控',root?.instruction)
    put('执行中追加',run.events?.filter(e=>e.kind==='message').map(e=>e.text).join('\n')||undefined)
    put('验收条件',criteria?.length?criteria.map((s,i)=>(i+1)+'. '+s).join('\n'):'未单独记录验收条件')
  } else {
    put('验收状态',runStage(run,store.accepted))
    if(run.checks?.length)for(const check of run.checks) {
      const actor=run.workers.find(w=>w.id===check.workerId)
      put(check.label,[verdicts[check.status],actor?.name,check.detail].filter(Boolean).join(' · '),{},'check')
    } else put('机器检查','未记录逐项机器检查结果')
    put('异常原因',run.error)
    if(run.submittedAt!=null)put('检查范围','本地预演仅核对派工与交付记录，未运行项目测试。')
    const files=store.filesFor(run.id)
    for(const [key,label] of [['delivery-files','交付文件'],['message','本轮输入'],['brief','任务简报'],['artifacts','Worker 记录']]) {
      const subset=files.filter(file=>file.resource===key)
      if(subset.length)put(label,subset.map(f=>f.name).join('\n'),{files:subset},'files')
    }
  }
  return rows
}

function same(a:DeliveryValue,b:DeliveryValue) {
  if(a.text!==b.text||a.prototype!==b.prototype||a.files?.length!==b.files?.length)return false
  return !a.files||a.files.every((f,i)=>{
    const prior=b.files![i]
    // Generated evidence has inline bodies. Uploads are aligned independently.
    return f.text!==undefined?f.text===prior.text:f.id===prior.id
  })
}

export function deliveryRows(versions:Version[],store:Data,mode:DeliveryMode,hashes:Fingerprints=new Map()):DeliveryRow[] {
  const columns=versions.map(v=>fields(v,store,mode))
  const labels=new Map<string,string>()
  for(const column of columns)for(const [key,field] of column)labels.set(key,field.label)
  const other=[...labels].flatMap(([id,label]):DeliveryRow[]=>{
    const cells=columns.map(column=>column.get(id)?.value)
    if(cells.some(cell=>cell?.files?.[0]?.resource==='message'))return evidenceRows({id,label,cells,changes:[]},hashes)
    const baseline=cells[0]
    const changes=cells.map((cell,i)=>i===0?undefined:!baseline?(cell?'新增':undefined):
      !cell?'移除':!same(baseline,cell)?'修改':undefined)
    return [{id,label,cells,changes}]
  })
  if(mode!=='content')return other
  const paragraphs=alignSections(versions.map(({run})=>({
    id:run.id,parts:!hasResult(run)&&run.submittedAt!=null?[]:sampleOf(run)?.paragraphs??[],
  })))
  return columns[0]?.size ? [...other,...paragraphs] : [...paragraphs,...other]
}
