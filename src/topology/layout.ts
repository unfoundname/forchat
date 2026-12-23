import type { Worker } from '../data/runs'

export interface Point { x: number; y: number }
export interface Vertex extends Point {
  worker: Worker
  branch?: { width:number; icon:number; tier:number; count:number; expanded:boolean }
}

// Give each terminal worker a lane. Internal nodes sit between their first and last child.
export function layout(workers: Worker[], size: Point, compact: boolean) {
  const nested = new Map<string | undefined, Worker[]>()
  for (const worker of workers) {
    const siblings = nested.get(worker.parent) ?? []
    siblings.push(worker)
    nested.set(worker.parent, siblings)
  }
  let lanes = 0, depth = 0
  const vertices: Vertex[] = []
  function descend(worker: Worker, column: number): number {
    const point = { worker, x: column, y: 0 }
    vertices.push(point)
    depth = Math.max(depth, column)
    const children = nested.get(worker.id)?.map(child => descend(child, column + 1))
    point.y = children ? (children[0] + children[children.length - 1]) / 2 : lanes++
    return point.y
  }
  nested.get(undefined)?.forEach(root => descend(root, 0))
  const vertical = size.x < 575
  const width = Math.max(size.x, vertical ? lanes * 99 : depth * 141 + 140)
  const height = Math.max(size.y, vertical ? (depth + 1) * 49 : lanes * (compact ? 79 : 96))
  // In a short vertical pane, tighten the icon and connector pitch before
  // shrinking the label. Very deep trees can still pan past the viewport.
  const pitch = height / (depth + 1)
  const tight = vertical && height < depth * 94 + 81
  const icon = tight ? Math.min(40, Math.floor(pitch * .45)) : 40
  const insetX = vertical ? Math.max(52, width * .16) : width * (depth <= 1 ? .27 : .115)
  const insetY = tight ? (pitch - 20)/2 :
    Math.max(compact ? 31 : 38, height * (vertical ? (depth < 2 ? .22 : .09) : .155))
  const bodyHeight = height - insetY * 2 - (compact ? 20 : 39)
  const byId = new Map<string, Vertex>()
  for (const point of vertices) {
    const column = point.x
    const lane = lanes <= 1 ? 0 : (point.y / (lanes - 1) - .5)
    const across = depth ? column / depth : .5
    point.x = insetX + (width - insetX * 2) * (vertical ? lane + .5 : across)
    point.y = insetY + bodyHeight * (vertical ? across : lane + .5)
    byId.set(point.worker.id, point)
  }
  const wires = vertices.filter(v => v.worker.parent).map(v => {
    const parent = byId.get(v.worker.parent!)!
    if (vertical) {
      const start = parent.y + icon/2 + (tight ? 20 : 23), end = v.y - icon/2 - (tight ? 2 : 5)
      const center = (start + end) / 2
      return { worker: v.worker, d: `M ${parent.x} ${start} C ${parent.x} ${center} ${v.x} ${center} ${v.x} ${end}` }
    }
    const radius = compact ? 27 : 35
    const x = parent.x + radius, y = parent.y
    const end = v.x - radius, dx = (end - x) * .48
    return { worker: v.worker, d: `M ${x} ${y} C ${x+dx} ${y} ${end-dx} ${v.y} ${end} ${v.y}` }
  })
  return { vertices, wires, width, height, vertical, icon }
}

