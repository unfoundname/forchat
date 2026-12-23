import { Puzzle, BookOpen, Workflow, type LucideIcon } from 'lucide-react'

export const tools = {
  workflows: { name:'工作流', icon:Workflow },
  knowledge: { name:'知识库', icon:BookOpen },
  plugins: { name:'插件', icon:Puzzle },
} satisfies Record<string, {name:string; icon:LucideIcon}>

export const workflowViews = { design:'编排', workers:'Worker 库', compare:'分析与比较' }
export type Tool = keyof typeof tools
export type WorkflowView = keyof typeof workflowViews
export type Comparison = 'flow'|'diff'|'worker'|'run'
type Destination = Tool | Exclude<WorkflowView,'design'>
export type Navigate = (destination:Destination, id?:string) => void
export type ToolLocation = {
  tool?:Tool
  item?:string
  workflowView?:WorkflowView
  comparison?:Comparison
  definition?:string
}

export function workflowRoute(id:string, view:WorkflowView, section?:string):ToolLocation {
  const comparison=view==='compare' && (section==='diff'||section==='flow'||section==='worker'||section==='run') ? section : undefined
  return {tool:'workflows',item:id,workflowView:view,definition:view==='workers'?section:undefined,comparison}
}

export function toolRoute(hash:string):ToolLocation|undefined {
  // Accept saved bookmarks from before workflow tabs were introduced.
  const legacy = hash.match(/^#(workers|compare)(?:\/([\w-]+))?$/)
  if (legacy) return workflowRoute('fullstack', legacy[1] as WorkflowView, legacy[2])
  const studio = hash.match(/^#workflows(?:\/([\w-]+)(?:\/(workers|compare)(?:\/([\w-]+))?)?)?$/)
  if (studio) return workflowRoute(studio[1] || 'fullstack', (studio[2] || 'design') as WorkflowView, studio[3])
  const match = /^#([a-z]+)(?:\/([\w-]+))?$/.exec(hash)
  if (!match || !Object.hasOwn(tools, match[1])) return
  return { tool:match[1] as Tool, item:match[2] }
}

export function toolHash({tool,item,workflowView,definition,comparison}:ToolLocation) {
  const base = '#' + tool + (item ? '/' + item : '')
  if (tool!=='workflows' || !workflowView || workflowView==='design') return base
  const section=definition??comparison
  return base + '/' + workflowView + (section ? '/' + section : '')
}

