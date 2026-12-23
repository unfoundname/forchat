import type { Definition, Workflow } from './types'

export type Point = { x:number; y:number }
export type Positions = Record<string,Point>

export function buildGraph(flow:Workflow, workers:Definition[]) {
  const byId = new Map(workers.map(w => [w.id,w]))
  const members = [...new Set([flow.root, ...flow.members])].filter(id => byId.has(id))
  const parents = new Map(members.map(id => [id, [] as string[]]))
  const children = new Map(members.map(id => [id, [] as string[]]))
  const loops = new Set<string>()
  const edges = flow.edges.filter(([a,b]) => {
    if (!children.has(a) || !parents.has(b) || children.get(a)!.includes(b)) return false
    if (a===b) {
      if (loops.has(a)) return false
      loops.add(a)
      return true
    }
    children.get(a)!.push(b)
    parents.get(b)!.push(a)
    return true
  })

  // A shared definition occupies a single slot after the last of its parents.
  const incoming = new Map(members.map(id => [id, parents.get(id)!.length]))
  const queue = members.filter(id => !incoming.get(id))
  const ranks = new Map(members.map(id => [id,0]))
  for (const id of queue) {
    for (const to of children.get(id)!) {
      ranks.set(to,Math.max(ranks.get(to)!,ranks.get(id)! + 1))
      incoming.set(to, incoming.get(to)! - 1)
      if (!incoming.get(to)) queue.push(to)
    }
  }
  const columns:string[][] = []
  members.forEach(id => (columns[ranks.get(id)!] ??= []).push(id))
  // Keep sibling order stable on ties and favor adjacent parents on joins.
  const cross = new Map<string,number>()
  for (const column of columns) {
    function average(id:string) {
      const list = parents.get(id)!
      return list.length ? list.reduce((sum,p) => sum+(cross.get(p) ?? .5),0)/list.length : .5
    }
    column.sort((a,b) => average(a)-average(b))
    column.forEach((id,i) => cross.set(id,(i+.5)/column.length))
  }
  return { byId, columns, edges, parents, children, loops }
}

export function connected(id:string|undefined, links:Map<string,string[]>) {
  const ids = new Set(id ? [id] : [])
  for (const key of ids) links.get(key)?.forEach(child => ids.add(child))
  return ids
}

export function place(columns:string[][], viewport:Point, hasLoop=false) {
  const layers = columns.length
  const lanes = Math.max(1,...columns.map(column => column.length))
  const vertical = viewport.x < 565 && layers > 1
  const cols = vertical ? lanes : layers
  const rows = vertical ? layers : lanes
  const compact = vertical || viewport.x < 750 || viewport.y < 340
  const icon = compact ? (vertical ? 38 : 45) : Math.min(68,Math.max(51,viewport.y*.136))
  const label = (compact ? 22 : 26) + (hasLoop ? 18 : 0)
  const width = Math.max(viewport.x,cols * (vertical ? 108 : 144))
  const height = Math.max(viewport.y,rows * ((vertical ? 85 : compact ? 78 : 108) + (hasLoop ? 24 : 0)))
  const points:Positions = {}
  const inset = Math.max(16, (width/cols)*.15)
  const gap = Math.max(10, (height/rows)*.12)
  columns.forEach((column,rank) => column.forEach((id,order) => {
    const axis = (rank+.5)/layers
    const lane = (order+.5)/column.length
    points[id] = {
      x:inset + (vertical ? lane : axis) * (width - 2*inset),
      y:gap + (vertical ? axis : lane) * (height - label - 2*gap),
    }
  }))
  return { width,height,vertical,compact,icon,label,points }
}

export type Layout = ReturnType<typeof place>

export function within(layout:Layout, p:Point) {
  const margin = layout.vertical ? 51 : 63
  return {
    x:Math.max(margin,Math.min(layout.width-margin,p.x)),
    y:Math.max(layout.icon/2+8,Math.min(layout.height-layout.icon/2-layout.label-8,p.y)),
  }
}

// Fan ports apart so every arrow remains visible on a many-to-one join.
function port(peers:string[], id:string, coordinate:(id:string)=>number, size:number) {
  if (peers.length < 2) return 0
  const position = [...peers].sort((a,b) => coordinate(a)-coordinate(b)).indexOf(id)
  return (position/(peers.length-1) - .5)*Math.min(size*.68, (peers.length-1)*13)
}

export function routes(graph:ReturnType<typeof buildGraph>, layout:Layout, positions:Positions) {
  const radius = layout.icon/2
  const dimensions = Object.values(positions)
  return graph.edges.map(([from,to]) => {
    const a = positions[from], b = positions[to]
    if (from===to) {
      // Loop around the definition, never expand the instance recursion into ranks.
      const right = layout.width - a.x, left = a.x
      const side = right >= radius+39 ? 1 : left > right ? -1 : 1
      const room = (side>0 ? right : left) - radius - 5
      const x = a.x + side*(radius+4), y = a.y
      const far = x + side*Math.min(72,room*1.21)
      const tip = radius*.37, bend = Math.min(radius+7,y-1,layout.height-y-1)
      const d = `M${x} ${y-tip} C${far} ${y-bend} ${far} ${y+bend} ${x} ${y+tip}`
      return {from,to,d}
    }
    const vertical = layout.vertical
      ? Math.abs(b.y-a.y) > layout.icon+layout.label
      : Math.abs(b.x-a.x) < layout.icon+20
    const axis = (p:Point) => vertical ? p.y : p.x
    const lane = (p:Point) => vertical ? p.x : p.y
    const order = (id:string) => lane(positions[id])
    const direction = axis(b)>=axis(a) ? 1 : -1
    const start = axis(a) + direction*(radius+4) + (vertical && direction>0 ? layout.label : 0)
    const end = axis(b) - direction*(radius+6) + (vertical && direction<0 ? layout.label : 0)
    const u = lane(a) + port(graph.children.get(from)!, to, order, layout.icon)
    const v = lane(b) + port(graph.parents.get(to)!, from, order, layout.icon)
    const pos = (main:number,other:number) => vertical ? other+' '+main : main+' '+other
    const mid = (start+end)/2
    let d = 'M'+pos(start,u)
    const blocked = dimensions.some(p => {
      const t = (axis(p)-start)/(end-start)
      return t>0 && t<1 && Math.abs(lane(p)-(u+(v-u)*t)) < (vertical ? 62 : radius+layout.label+8)
    })
    if (blocked) {
      // Carry long edges past intermediate ranks along the outside rail.
      const limit = vertical ? layout.width : layout.height
      const rail = u+v < limit ? 6 : limit-6
      const arc = direction*Math.min(54,Math.abs(end-start)*.35)
      d += ' C'+pos(start+arc,u)+' '+pos(start+arc/3,rail)+' '+pos(start+arc,rail)
      d += ' L'+pos(end-arc,rail)+' C'+pos(end-arc/3,rail)+' '+pos(end-arc,v)+' '+pos(end,v)
    } else {
      d += ' C'+pos(mid,u)+' '+pos(mid,v)+' '+pos(end,v)
    }
    return {from,to,d}
  })
}

