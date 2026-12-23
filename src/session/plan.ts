import type { Run } from '../data/runs'
import type { Catalog } from '../studio/catalog'
import type { FileItem } from '../files/files'
import { dispatch } from './execution'
import type { Conversation, Turn } from './model'

export interface PlanEdit {
  title:string
  requirements:string
  acceptance:string[]
  baseRunId?:string
  attachmentIds:string[]
  shareInputs:boolean
}

export const proposalRequested=(body:string)=>/^(?:请)?(?:先记[下录]|先存[一下为]|先别做|暂不执行|暂不开工|只记[下录]|先讨论|记为提议)|(?:先不执行|先别开工|暂不派发)[。！]?$/u.test(body.trim())
export function inputsFor(turn:Turn,siblings:Turn[]) {
  const cited=turn.citedAttachmentId&&siblings.flatMap(t=>t.attachments??[]).find(f=>f.id===turn.citedAttachmentId&&!f.localOnly)
  return [...cited?[cited]:[],...(turn.attachments??[]).filter(f=>!f.localOnly)]
}

export function planFor({turn,session,catalog,records,accepted,inputs,defer,edit}:{
  turn:Turn;session:Conversation;catalog:Catalog;records:Run[];accepted:string[];inputs:FileItem[]
  defer:boolean;edit?:PlanEdit
}):Turn {
  const now=Date.now()
  const parentRun=records.find(r=>r.id===turn.revise && session.runIds.includes(r.id) &&
    (r.status==='review'||r.status==='done'||r.status==='feedback'||accepted.includes(r.id)))
  const candidates=records.filter(r=>accepted.includes(r.id) &&
    (r.projectId ? r.projectId===session.projectId : session.project===r.project))
    .sort((a,b)=>accepted.indexOf(b.id)-accepted.indexOf(a.id))
  const baseRunId=edit?edit.baseRunId:candidates.find(r=>r.id===parentRun?.id)?.id??candidates[0]?.id
  if(baseRunId&&!candidates.some(r=>r.id===baseRunId))throw new Error('起始版本已变化，请重新选择。')
  const requirements=edit?.requirements.trim()||turn.body
    .replace(/^(?:请)?(?:先记[下录]|先存[一下为]|先别做|暂不执行|暂不开工|只记[下录]|先讨论|记为提议)[：，。、\s]*/u,'').trim()||turn.body
  const runId=turn.prepared?.id??'run-'+crypto.randomUUID()
  const selected=edit?inputs.filter(f=>edit.attachmentIds.includes(f.id)):inputs
  const run=dispatch({id:runId,requestId:'request-'+turn.id,sessionId:session.id,project:session.project,
    now,body:requirements,filenames:selected.map(f=>f.name),parentRun,flows:catalog.flows,workers:catalog.workers})
  const root=run.workers[0]
  const childChecks=[...new Set(run.workers.slice(1).flatMap(w=>w.checks??[]))]
  const acceptance=edit?.acceptance??(childChecks.length?childChecks:root.checks??[])
  const version=catalog.versions[run.workflowId]?.at(-1)?.version
  const attachmentIds=selected.map(file=>file.id)
  const title=edit?.title.trim()||run.title
  Object.assign(run,{title,projectId:session.projectId,baseRunId,acceptance,
    source:{sessionId:session.id,messageId:turn.id,attachmentIds},workflowVersion:version})
  root.task=title
  root.checks=acceptance
  if (turn.reference)root.instruction+='\n引用：'+turn.reference
  if (turn.referenceText?.startsWith('preview://'))root.instruction+='\n选取元素：\n'+turn.referenceText
  if (turn.reference?.startsWith('并排验收')&&turn.referenceText)root.instruction+='\n交付原文：\n'+turn.referenceText
  if(edit)root.instruction+='\n按随附的 '+acceptance.length+' 项验收条件逐项核对。'
  for(const worker of run.workers) {
    worker.inputIds=(!worker.parent||edit?.shareInputs&&!worker.auxiliary)?attachmentIds:[]
    worker.delivery=1
  }
  if(run.sample) {
    run.sample.request=turn.body
    if(edit) {
      run.sample.artifactTitle=title+' · 交付说明'
      run.sample.paragraphs=run.sample.paragraphs.map(p=>p.title==='验收要点'?
        {...p,text:acceptance.map((s,i)=>(i+1)+'. '+s).join('\n')}:p)
    }
  }
  return {...turn,proposal:{status:defer?'proposed':'confirmed',original:turn.body,title,requirements,
    acceptance,runIds:defer?[]:[run.id]},
    prepared:defer?run:undefined,execution:defer?undefined:run,runId:defer?undefined:run.id,
    attachments:turn.attachments?.map(f=>({...f,messageId:turn.id,runId:!defer&&attachmentIds.includes(f.id)?run.id:undefined}))}
}

