import type { Worker } from '../data/runs'
import type { Point, Vertex } from './layout'

export function indexBranches(workers: Worker[]) {
  const byId = new Map(workers.map(worker => [worker.id, worker]))
  const children = new Map<string, Worker[]>()
  const roots: Worker[] = []
  for (const worker of workers) {
    if (worker.parent) {
      const list = children.get(worker.parent) ?? []
      list.push(worker)
      children.set(worker.parent,list)
    } else roots.push(worker)
  }
  const counts = new Map<string, number>()
  function count(node: Worker): number {
    const total = (children.get(node.id) ?? []).reduce((sum,w) => sum + 1 + count(w), 0)
    if (total) counts.set(node.id,total)
    return total
  }
  roots.forEach(count)
  const groups = [...counts.keys()].filter(id => byId.get(id)?.parent)
  function ancestors(id?:string) {
    const chain = new Set<string>()
    let parent = id && byId.get(id)?.parent
    while (parent) {
      chain.add(parent)
      parent = byId.get(parent)?.parent
    }
    return chain
  }
  const labels = new Map<string,string>()
  const occurrences = new Map<string,Worker[]>()
  workers.forEach(worker => {
    const role = occurrences.get(worker.name) ?? []
    role.push(worker)
    occurrences.set(worker.name,role)
  })
  for (const role of occurrences.values()) {
    if (role.length > 1) role.forEach((w,i) => labels.set(w.id,w.name + ' ' + String(i+1).padStart(2,'0')))
  }
  return { byId, children, roots, counts, groups, ancestors, labels }
}

type Tree = ReturnType<typeof indexBranches>
type Entry = { worker:Worker; depth:number }

/** A filtered view keeps the original worker references, parent links and
 * instance numbering. Never substitute a direct wire for a hidden ancestor. */
export function problemProjection(tree:Tree,problemIds:readonly string[]) {
  const targets=new Set<string>()
  const visible=new Set<string>()
  for(const id of problemIds) {
    if(!tree.byId.has(id))continue
    targets.add(id)
    visible.add(id)
    for(const parent of tree.ancestors(id))visible.add(parent)
  }
  if(!targets.size)return {targets,tree,workers:[]}
  const workers=[...tree.byId.values()].filter(worker=>visible.has(worker.id))
  return {targets,workers,tree:indexBranches(workers)}
}

// Wide layouts give each first-level branch its own column. Within a column,
// preorder and indentation preserve the actual parentage at every depth.
export function branchLayout(tree:Tree, size:Point, expanded:Set<string>, dynamic=false, focused=false) {
  const roots = tree.roots
  const root = roots[0]
  const first = tree.children.get(root?.id) ?? []
  // Deep chains and broad fan-outs read better as a single indented outline
  // than as one narrow column per direct child.
  const narrow = size.x < 730 || roots.length !== 1 || !first.length ||
    (dynamic && (first.length === 1 || first.length * 165 > size.x))
  const lanes = narrow ? roots : first
  const groups = lanes.map(lane => {
    const entries:Entry[] = []
    function visit(worker:Worker,depth:number) {
      entries.push({worker,depth})
      if (!worker.parent || expanded.has(worker.id))
        tree.children.get(worker.id)?.forEach(child => visit(child,depth+1))
    }
    visit(lane,0)
    return entries
  })
  const maxDepth = Math.max(0, ...groups.flat().map(entry => entry.depth))
  const indent = dynamic && narrow ? Math.max(15, Math.min(26, (size.x - 205) / Math.max(1,maxDepth))) : 26
  const rows = Math.max(1,...groups.map(group => group.length))
  const tight = focused && narrow && size.y<220
  const baseStep = tight?36:(size.y < 328 || (narrow && rows > 6)) ? 40 : 48
  const slack = Math.max(0, size.y - (narrow ? 20 : 102) - rows * baseStep)
  const step = baseStep + Math.min(20, slack*.5 / rows)
  const trunk = narrow ? 0 : 80 + Math.min(95, slack*.37)
  const laneWidth = 156 + maxDepth*indent
  const naturalHeight = trunk + (tight?12:22) + step*rows
  const width = Math.max(24 + lanes.length*laneWidth,size.x)
  const height = Math.max(naturalHeight,size.y)
  const column = (width-24)/lanes.length
  const start = (height-naturalHeight)/2 + (tight?6:10)
  const vertices:Vertex[] = []
  const wires: {worker:Worker; d:string; nested?:boolean}[] = []
  const anchors = new Map<string,Point>()
  function write(worker:Worker, left:number, y:number, nodeWidth:number, tier:number) {
    const icon = tier === 0 && !tight ? 40 : tier <= 1 ? 33 : 28
    const count = worker.parent ? tree.counts.get(worker.id) ?? 0 : 0
    vertices.push({
      worker, x:left + nodeWidth/2, y,
      branch:{ width:nodeWidth, icon, tier, count, expanded:expanded.has(worker.id) },
    })
    anchors.set(worker.id, {x:left+icon/2+3, y:y+icon/2+1})
    const parent = worker.parent && anchors.get(worker.parent)
    if (!parent) return
    if (tier === 1 && !narrow) {
      const x1 = width/2, y1 = parent.y + 4, x2 = left + nodeWidth/2, y2 = y-23
      const middle = (y1+y2)/2
      wires.push({worker,d:`M${x1} ${y1} C${x1} ${middle} ${x2} ${middle} ${x2} ${y2}`})
    } else {
      const bend = Math.min(6,left-parent.x)
      wires.push({worker,nested:true,d:`M${parent.x} ${parent.y} V${y-bend} Q${parent.x} ${y} ${parent.x+bend} ${y} H${left+1}`})
    }
  }
  if (!narrow) {
    const rootWidth = dynamic ? Math.min(310,Math.max(156,root.task.length*12+66)) : 156
    write(root,(width-rootWidth)/2,start+22,rootWidth,0)
  }
  groups.forEach((entries,i) => {
    const top = start + step/2 + trunk
    const lane = Math.min(column-8,Math.max(laneWidth-8,narrow ? 335 : 216))
    const left = 12+column*i+(column-lane)/2
    entries.forEach(({worker,depth},j) => {
      write(worker,left+depth*indent,top+j*step,lane-depth*indent,depth + (narrow ? 0 : 1))
    })
  })
  return { vertices,wires,width,height,vertical:false }
}

