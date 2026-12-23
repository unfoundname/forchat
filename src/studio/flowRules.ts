import type { Definition, Workflow } from './types'

type Graph = Map<string, Set<string>>

export function checkLimits(flow:Workflow) {
  if (flow.maxDepth !== undefined && (!Number.isSafeInteger(flow.maxDepth) || flow.maxDepth < 1))
    return '最大深度必须是正整数'
  if (flow.maxWorkers !== undefined && (!Number.isSafeInteger(flow.maxWorkers) || flow.maxWorkers < 1))
    return '实例上限必须是正整数'
  if (flow.edges.some(([a,b])=>a===b) && !flow.maxDepth)
    return '自派发需要明确设置最大深度'
}

function indexFlow(flow: Workflow, workers: Definition[]) {
  const issues: string[] = []
  const invalid = checkLimits(flow)
  if (invalid) issues.push(invalid)
  const recursive = new Set<string>()
  const library = new Map(workers.map(worker => [worker.id, worker]))
  const name = (id: string) => library.get(id)?.name ?? id
  const members = new Set<string>()
  const graph: Graph = new Map()
  for (const id of flow.members) {
    if (members.has(id)) {
      issues.push('重复引用了 ' + name(id))
      continue
    }
    members.add(id)
    if (library.has(id)) graph.set(id, new Set())
    else issues.push('Worker 库中找不到引用的 ' + id)
  }
  if (!flow.root || !graph.has(flow.root)) issues.push('请选择工作流中的一个有效 Worker 作为主控')

  // Keep structural links even when permission has been revoked. The editor must
  // still identify cycles and let the user remove the offending links.
  for (const [from, to] of flow.edges) {
    const children = graph.get(from)
    if (!children || !graph.has(to)) {
      issues.push('派发关系悬空，检查 ' + name(from) + ' 与 ' + name(to) + ' 的引用')
      continue
    }
    if (children.has(to) || (from===to && recursive.has(from))) {
      issues.push(name(from) + ' 重复派发给 ' + name(to))
      continue
    }
    // Self-dispatch is a bounded instance expansion, not a second template in the DAG.
    if (from===to) recursive.add(from)
    else {
      children.add(to)
      if (to === flow.root) issues.push('主控不能作为子 Worker 接收派发')
    }
    if (!library.get(from)!.delegates.includes(to)) {
      issues.push(name(from) + ' 无权派发给 ' + name(to))
    }
  }
  return { graph, library, name, issues }
}

function walk(graph: Graph, start: string) {
  const seen = new Set<string>()
  if (graph.has(start)) seen.add(start)
  // Set iteration visits newly inserted IDs in insertion order, once per ID.
  for (const id of seen) for (const child of graph.get(id)!) seen.add(child)
  return seen
}

export function inspectFlow(flow: Workflow, workers: Definition[]) {
  const { graph, name, issues } = indexFlow(flow, workers)
  const reachable = walk(graph, flow.root)
  if (reachable.size) {
    for (const id of graph.keys()) {
      if (!reachable.has(id)) issues.push('从主控无法到达 ' + name(id))
    }
  }

  // A shared child enters the order only after all its parents have entered it.
  const incoming = new Map<string, number>()
  for (const children of graph.values()) {
    for (const id of children) incoming.set(id, (incoming.get(id) ?? 0) + 1)
  }
  const order = [...graph.keys()].filter(id => !incoming.has(id))
  for (const id of order) {
    for (const child of graph.get(id)!) {
      const remaining = incoming.get(child)! - 1
      incoming.set(child, remaining)
      if (!remaining) order.push(child)
    }
  }
  if (order.length !== graph.size) issues.push('派发关系存在循环，请移除形成回路的连线')
  return { issues, order, reachable: [...reachable] }
}

export function changeEdge(flow: Workflow, workers: Definition[], from: string, to: string):
  { flow: Workflow; error?: string } {
  const edges = flow.edges.filter(([a,b]) => a !== from || b !== to)
  if (edges.length !== flow.edges.length) return { flow: { ...flow, edges } }

  const members = flow.members.includes(to) ? flow.members : [...flow.members, to]
  const { graph, library, name } = indexFlow({ ...flow, members }, workers)
  if (!flow.root || !flow.members.includes(flow.root) || !graph.has(flow.root)) {
    return { flow, error: '请先指定有效的主控 Worker' }
  }
  if (!flow.members.includes(from) || !graph.has(from)) return { flow, error: '派发方必须是工作流中已有的 Worker' }
  if (!graph.has(to)) return { flow, error: 'Worker 库中找不到 ' + to }
  if (from!==to && to === flow.root) return { flow, error: '主控不能作为子 Worker 接收派发' }
  if (from!==to && walk(graph, to).has(from)) return { flow, error: '这条派发关系会形成循环' }
  if (!library.get(from)!.delegates.includes(to)) {
    return { flow, error: name(from) + ' 无权派发给 ' + name(to) }
  }
  const next:Workflow = { ...flow, members, edges: [...edges, [from, to]] }
  const invalid = checkLimits(next)
  if (invalid) return {flow,error:invalid}
  return {flow:next}
}

export function dropMember(flow: Workflow, id: string): Workflow {
  if (id === flow.root) return flow
  return {
    ...flow,
    members: flow.members.filter(member => member !== id),
    edges: flow.edges.filter(([from, to]) => from !== id && to !== id),
  }
}
