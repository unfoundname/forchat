import type { GlyphName } from '../shared/Glyph'

export interface Definition {
  id:string
  name:string
  glyph:GlyphName
  group:string
  description:string
  prompt:string
  model:string
  skills:string[]
  mcp:string[]
  tools:string[]
  hooks:string[]
  delegates:string[]
}

export type Edge = [string,string]
export interface Workflow {
  id:string
  name:string
  description:string
  root:string
  members:string[]
  edges:Edge[]
  hooks:string[]
  /** The entry instance is at depth zero. */
  maxDepth?:number
  maxWorkers?:number
}

