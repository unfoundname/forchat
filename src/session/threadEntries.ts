import type { OutputFocus } from './origins'
import type { Run } from '../data/runs'
import { outputNames } from '../files/runFiles'
import { sampleOf } from '../data/sessionSamples'
import { observing } from './runtime'
import type { Turn } from './model'

export const entryNames={user:'我的消息',agent:'Agent 回复',file:'附件',reference:'引用'}
export type EntryKind=keyof typeof entryNames
type ThreadEntry={key:string;kind:EntryKind;text:string;time?:number;order:number
  output?:OutputFocus
}

export function replyOf(run:Run) {
  if(!observing(run))return sampleOf(run)?.reply??''
  if(run.status==='queued')return '同项目已有任务在执行。当前排在第 '+run.position+' 位，轮到后自动开始。'
  if(run.status==='paused')return '执行已暂停。恢复后会继续本轮分工。'
  if(run.status==='failed')return '机器检查未通过。'+run.error
  if(run.status==='stopped')return '执行已停止，已保留本轮活动记录。'
  return run.workers[0].action+'。这次预演包含 '+run.workers.length+' 个 Worker，完成后可在这里查看交付说明。'
}

export function groupRuns(turns:Turn[],runs:Run[]) {
  const groups=new Map<string,Run[]>()
  const owner=new Map(turns.map(t=>[t.runId,t.id]))
  for(const run of runs) {
    const key=run.source?.messageId??owner.get(run.id)
    if(!key)continue
    if(!groups.has(key))groups.set(key,[])
    groups.get(key)!.push(run)
  }
  return groups
}

// Keep the index in the same order as the rendered transcript, including retries.
export function threadEntries(turns:Turn[],runs:Run[],includeOutputs=false) {
  const entries:ThreadEntry[]=[]
  const groups=groupRuns(turns,runs)
  let order=0
  function push(key:string,kind:EntryKind,text?:string,time?:number) {
    if(text)entries.push({key,kind,text,time,order})
  }
  function exchange(run:Run,seed=false) {
    const sample=sampleOf(run)
    if(seed)push('user/'+run.id,'user',sample?.request)
    push('question/'+run.id,'agent',sample?.clarification?.question)
    push('clarify/'+run.id,'user',sample?.clarification?.answer)
    push('reply/'+run.id,'agent',replyOf(run),run.submittedAt)
    if(includeOutputs)for(const file of outputNames(run))entries.push({
      key:'reply/'+run.id,kind:'file',text:file.name,order,
      output:{runId:run.id,fileId:file.id,name:file.name,category:file.category},
    })
  }
  for(const run of runs)if(!run.submittedAt){order++;exchange(run,true)}
  for(const turn of turns) {
    order++
    push('reference/'+turn.id,'reference',turn.reference,turn.created)
    push('turn/'+turn.id,'user',turn.body,turn.created)
    for(const f of turn.attachments??[])push('file/'+f.id,'file',f.name,turn.created)
    push('answer/'+turn.id,'agent',turn.answer,turn.created)
    for(const run of groups.get(turn.id)??[])exchange(run)
  }
  return entries
}

export function matchingEntries(entries:ThreadEntry[],query:string,context='',kind?:EntryKind) {
  // Ctrl+F follows the literal phrase, including spaces and run numbers.
  // Global search also supports mixing project and message keywords.
  const phrase=query.trim().toLowerCase()
  const terms=(context?phrase.split(/\s+/):[phrase]).filter(Boolean)
  if(!terms.length)return []
  const scope=context.toLowerCase()
  return entries.flatMap(entry=>{
    if(kind&&kind!==entry.kind)return []
    const lower=entry.text.toLowerCase()
    if(!terms.every(t=>lower.includes(t)||scope.includes(t)))return []
    const term=terms.find(t=>!scope.includes(t))??terms.find(t=>lower.includes(t))
    if(!term)return []
    const index=lower.indexOf(term)
    const from=Math.max(0,index-14)
    const title=(from?'…':'')+entry.text.slice(from,from+86).replace(/\s+/g,' ')+(from+86<lower.length?'…':'')
    const score=lower===query?3:lower.startsWith(query)?2:lower.includes(query)?1:0
    return [{...entry,term,title,score}]
  }).reverse()
}
