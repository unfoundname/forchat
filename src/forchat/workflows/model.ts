import type {HostWorkflow,Raw} from '../types'
import type {Definition,Edge,Workflow} from '../../studio/types'
import type {GlyphName} from '../../shared/Glyph'

export function object(value:unknown):Raw|undefined {
  if(value&&typeof value==='object'&&!Array.isArray(value))return value as Raw
}

export function strings(value:unknown):string[] {
  return Array.isArray(value)?value.filter((v):v is string=>typeof v==='string'&&!!v.trim()):[]
}

export const text=(value:unknown)=>typeof value==='string'?value:''
export const safeName=(name:string)=>!!name&&name!=='.'&&name!=='..'&&!/[\\/\u0000-\u001f]/.test(name)
const limit=(value:unknown)=>typeof value==='number'&&Number.isSafeInteger(value)?value:undefined
export const version=(item:Raw)=>typeof item.version==='number'||typeof item.version==='string'?'v'+item.version:''
export const stateOf=(flow:HostWorkflow)=>flow.enabled?'已启用':flow.raw.draft===true?'草稿':'未启用'

function glyph(name:string,root:string,delegates:string[]):GlyphName {
  if(name===root)return 'control'
  if(/review|verify|audit|审查|复核/.test(name))return 'review'
  if(/test|check|qa|验收/.test(name))return 'test'
  if(delegates.length)return 'orchestrator'
  if(/design|ux|设计/.test(name))return 'design'
  if(/front|web|页面/.test(name))return 'browser'
  if(/data|db|数据库/.test(name))return 'database'
  if(/server|backend|api/.test(name))return 'server'
  if(/code|dev|work|开发/.test(name))return 'terminal'
  return 'document'
}

// These are definitions, not dispatched instances. Preserve self edges and
// distinguish the alias inside the package from the referenced worker name.
export function design(item:HostWorkflow) {
  const {raw}=item
  const list=Array.isArray(raw.nodes)?raw.nodes:[]
  const nodes=new Map<string,Raw>()
  for(const entry of list) {
    const node=object(entry),name=text(node?.name)
    if(!node||!safeName(name)||nodes.has(name)||name==='__proto__')return
    nodes.set(name,node)
  }
  const root=text(raw.entry)
  if(!nodes.has(root))return
  const edges=(Array.isArray(raw.edges)?raw.edges:[]).map(e=>object(e)).filter(e=>e!=null)
  const wires:Edge[]=[]
  const workers:Definition[]=[]
  for(const [name,node] of nodes) {
    const delegates=Array.isArray(node.canSpawn)?strings(node.canSpawn):edges.filter(e=>e.from===name).map(e=>text(e.to))
    for(const child of delegates)if(nodes.has(child))wires.push([name,child])
    const tools=strings(node.tools)
    workers.push({id:name,name,glyph:glyph(name,root,delegates),group:text(node.use),
      description:text(node.description),prompt:'',model:'',skills:strings(node.skills),tools,
      mcp:tools.filter(t=>t.startsWith('mcp__')),hooks:Object.keys(object(node.hooks)??{}),delegates})
  }
  const limits=object(raw.limits)
  const flow:Workflow={id:'forchat:'+item.id,name:item.name,description:text(raw.description),root,
    members:[...nodes.keys()],edges:wires,hooks:Object.keys(object(raw.hooks)??{}),
    maxDepth:limit(limits?.max_depth),maxWorkers:limit(limits?.max_workers)}
  const capacityText=[
    ['并发执行',limit(limits?.max_concurrent)],
    ['活跃上限',flow.maxWorkers],
    ['累计上限',limit(limits?.max_total_workers)],
  ].flatMap(([title,amount])=>typeof amount==='number'&&amount>0?[title+' '+amount]:[]).join('　')
  return {flow,workers,capacityText}
}

export function display(value:unknown) {
  if(value===undefined)return '未声明'
  if(value===null)return '未设置'
  if(typeof value==='boolean')return value?'是':'否'
  if(Array.isArray(value)&&value.every(v=>typeof v==='string'))return value.join('、')||'无'
  return typeof value==='object'?JSON.stringify(value,null,2):String(value)
}
