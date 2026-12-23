import { expect, test } from 'playwright/test'
import { changeEdge, dropMember, inspectFlow } from '../src/studio/flowRules'
import type { Definition, Workflow } from '../src/studio/types'

function worker(id: string, delegates: string[] = []): Definition {
  return {
    id, name:id, delegates, glyph:'control', group:'', description:'', prompt:'', model:'',
    skills:[], mcp:[], hooks:[], tools:[],
  }
}
const workers = [
  worker('主控', ['前端','后端']), worker('前端', ['联调']), worker('后端', ['联调']),
  worker('联调', ['主控','前端','验收']), worker('验收'),
]
const flow: Workflow = {
  id:'app', name:'软件开发', description:'', root:'主控', hooks:[],
  members:['联调','后端','前端','主控'],
  edges:[['主控','前端'],['主控','后端'],['前端','联调'],['后端','联调']],
}

test('共享子节点只出现一次，调试顺序在两个上级之后', () => {
  const { issues, order, reachable } = inspectFlow(flow, workers)
  expect(issues).toEqual([])
  expect(order).toEqual(['主控','前端','后端','联调'])
  expect(reachable).toEqual(['主控','前端','后端','联调'])
  const oneParent = changeEdge(flow, workers, '前端', '联调')
  expect(inspectFlow(oneParent.flow, workers).issues).toEqual([])
})

test('派发给库中 Worker 自动增加引用，解除关系保留孤立节点，可重新接入', () => {
  const added = changeEdge(flow, workers, '联调', '验收')
  expect(added.error).toBeUndefined()
  expect(inspectFlow(added.flow, workers).order.at(-1)).toBe('验收')
  expect(flow.members).not.toContain('验收')
  const removed = changeEdge(added.flow, workers, '联调', '验收').flow
  expect(removed.members).toContain('验收')
  expect(removed.edges).toEqual(flow.edges)
  const check = inspectFlow(removed, workers)
  expect(check.reachable).not.toContain('验收')
  expect(check.issues).toContainEqual(expect.stringMatching(/无法到达.*验收/))
  expect(changeEdge(removed, workers, '联调', '验收').flow).toEqual(added.flow)
})

test('拒绝越权、缺失的端点、指向主控、直接或间接循环，保留原图', () => {
  for (const [from, to] of [
    ['前端','验收'], ['验收','联调'], ['联调','缺失'], ['联调','主控'], ['联调','联调'], ['联调','前端'],
  ]) {
    const result = changeEdge(flow, workers, from, to)
    expect(result.error).toBeTruthy()
    expect(result.flow).toBe(flow)
  }
  const noRoot = { ...flow, root:'不存在' }
  expect(changeEdge(noRoot, workers, '联调','验收').error).toBeTruthy()
  expect(inspectFlow(noRoot, workers).reachable).toEqual([])
})

test('检查导入数据的缺失引用、悬空边、重复引用和重复派发', () => {
  const broken: Workflow = {
    ...flow, members:[...flow.members,'前端','缺失'],
    edges:[...flow.edges,['前端','联调'],['联调','验收'],['主控','缺失']],
  }
  const { issues, order } = inspectFlow(broken, workers)
  expect(issues.join(' ')).toMatch(/找不到.*缺失/)
  expect(issues.join(' ')).toContain('悬空')
  expect(issues.join(' ')).toContain('重复引用')
  expect(issues.join(' ')).toContain('重复派发')
  expect(order).toEqual(inspectFlow(flow, workers).order)
})

test('与主控断开的循环也能检出，权限收回后仍允许解除原有关系', () => {
  const cyclic: Workflow = { ...flow, edges:[['前端','联调'],['联调','前端']] }
  const restricted = workers.map(w => w.id === '联调' ? {...w, delegates:[]} : w)
  const check = inspectFlow(cyclic, restricted)
  expect(check.reachable).toEqual(['主控'])
  expect(check.issues.join(' ')).toContain('循环')
  expect(check.issues.join(' ')).toContain('无权派发')
  const repaired = changeEdge(cyclic, restricted, '联调', '前端')
  expect(repaired.flow.edges).toEqual([['前端','联调']])
  expect(inspectFlow(repaired.flow, restricted).issues.join(' ')).not.toContain('循环')
})

test('主控不可移除，移除中间引用时保留其余分支及共享节点', () => {
  expect(dropMember(flow, '主控')).toBe(flow)
  const smaller = dropMember(flow, '前端')
  expect(smaller.edges).toEqual([['主控','后端'],['后端','联调']])
  expect(smaller.members).toEqual(['联调','后端','主控'])
  expect(inspectFlow(smaller, workers).issues).toEqual([])
  expect(flow.edges).toHaveLength(4)
})
