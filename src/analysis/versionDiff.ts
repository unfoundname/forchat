import type { WorkflowSnapshot as Snapshot } from '../studio/versions'
import { initialWorkers } from '../studio/seeds'
import type { Definition } from '../studio/types'
import { glyphCatalog, type GlyphName } from '../shared/Glyph'

export type FieldValue = string | string[]
export type ChangeType = '新增' | '修改' | '移除'
export interface VersionField { label:string; before?:FieldValue; after?:FieldValue }
export interface Change {
  key:string
  area:'Worker' | '派发关系' | '工作流'
  type:ChangeType
  title:string
  glyph?:GlyphName
  fields:VersionField[]
}

function title(s:Snapshot,id:string) {
  return s.workers.find(w=>w.id===id)?.name ?? s.delegateNames?.[id] ??
    initialWorkers.find(w=>w.id===id)?.name ?? id
}
const fields: [keyof Omit<Definition,'id'>,string][] = [
  ['name','名称'],['description','职责'],['model','模型'],['prompt','提示词'],
  ['skills','Skills'],['mcp','MCP'],['tools','Tools'],['hooks','Hooks'],
  ['delegates','可派发的 Worker'],['group','分组'],['glyph','图标'],
]
function display(s:Snapshot,w:Definition|undefined,k:typeof fields[number][0]) {
  if (!w) return undefined
  if (k==='glyph') return glyphCatalog[w.glyph]
  if (k==='delegates') return w.delegates.map(id=>id===w.id?'同模板自派发':title(s,id))
  return w[k]
}

// Compare by stable IDs. A renamed worker retains both its history and connections.
export function compareSnapshots(before:Snapshot, after:Snapshot): Change[] {
  if (before.flow.id!==after.flow.id) throw new Error('请选择同一工作流的两个版本')
  const changes:Change[] = []
  const old = new Map(before.workers.map(w=>[w.id,w]))
  const next = new Map(after.workers.map(w=>[w.id,w]))
  for (const id of new Set([...next.keys(),...old.keys()])) {
    const a=old.get(id), b=next.get(id)
    const diff = fields.flatMap(([key,label])=>{
      if (JSON.stringify(a?.[key])===JSON.stringify(b?.[key])) return []
      const previous=display(before,a,key), current=display(after,b,key)
      if (!previous?.length && !current?.length) return []
      return [{label,before:previous,after:current}]
    })
    if (diff.length) changes.push({
      key:'worker-'+id,area:'Worker',type:!a?'新增':!b?'移除':'修改',
      title:(b??a)!.name,glyph:(b??a)!.glyph,fields:diff,
    })
  }
  changes.sort((a,b)=>Number(b.type==='修改')-Number(a.type==='修改'))

  function connections(s:Snapshot) {
    return new Map(s.flow.edges.map(([a,b])=>[JSON.stringify([a,b]),a===b?title(s,a)+' 自派发':title(s,a)+' 派发给 '+title(s,b)]))
  }
  const earlier=connections(before), later=connections(after)
  for (const key of new Set([...later.keys(), ...earlier.keys()])) {
    if (earlier.has(key) && later.has(key)) continue
    changes.push({key:'edge-'+key,area:'派发关系',type:later.has(key)?'新增':'移除',
      title:later.get(key) ?? earlier.get(key)!,
      fields:[{label:'派发关系',before:earlier.get(key),after:later.get(key)}]})
  }
  const a=before.flow, b=after.flow
  const settings:VersionField[] = []
  if (a.name!==b.name) settings.push({label:'名称', before:a.name, after:b.name})
  if (a.description!==b.description) settings.push({label:'用途',before:a.description,after:b.description})
  if (a.root!==b.root) settings.push({label:'主控',before:title(before,a.root),after:title(after,b.root)})
  const limit=(value?:number)=>value===undefined?'未设置':String(value)
  if (a.maxDepth!==b.maxDepth) settings.push({label:'最大深度',before:limit(a.maxDepth),after:limit(b.maxDepth)})
  if (a.maxWorkers!==b.maxWorkers) settings.push({label:'实例上限',before:limit(a.maxWorkers),after:limit(b.maxWorkers)})
  if (settings.length) changes.push({key:'metadata',area:'工作流',type:'修改',title:'基本信息',fields:settings})
  if (JSON.stringify(a.hooks)!==JSON.stringify(b.hooks)) {
    changes.push({key:'hooks',area:'工作流',type:'修改',title:'工作流 Hooks',
      fields:[{label:'Hooks',before:a.hooks,after:b.hooks}]})
  }
  return changes
}

// Mirrors the local WorkflowChangeSet contract. This is a report, not a package install.
export function changeSet(before:Snapshot,after:Snapshot) {
  const changes=compareSnapshots(before,after)
  const describe=(value?:FieldValue) => Array.isArray(value) ? JSON.stringify(value) : value || ''
  const diff=changes.flatMap(change=>[
    '@@ '+change.area+' / '+change.title+' @@',
    ...change.fields.flatMap(field=>[
      ...describe(field.before).split('\n').map(line=>'- '+field.label+' '+line),
      ...describe(field.after).split('\n').map(line=>'+ '+field.label+' '+line),
    ]),
  ]).join('\n')
  return {
    workflow_id:before.flow.id,base_version:before.version,new_version:after.version,
    kind:'patch',changed_files:[],
    diff,checks:[],validation:'pending',created_at:Date.now()/1000,
  }
}

