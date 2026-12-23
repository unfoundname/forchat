import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { upgradeCatalog } from '../src/studio/catalog'
import { compareSnapshots } from '../src/analysis/versionDiff'
import { buildGraph, place, routes } from '../src/studio/designLayout'
import { changeEdge, inspectFlow } from '../src/studio/flowRules'
import { initialFlows, initialWorkers } from '../src/studio/seeds'
import type { Definition, Edge, Workflow } from '../src/studio/types'
import type { WorkflowSnapshot } from '../src/studio/versions'

function definition(id: string, delegates: string[]): Definition {
  return {
    id, name:id, delegates, glyph:'control', group:'', description:'', prompt:'', model:'',
    skills:[], mcp:[], tools:[], hooks:[],
  }
}

const workers = [
  definition('lead', ['work']),
  definition('work', ['work', 'reviewer']),
  definition('reviewer', ['work']),
]
const flow: Workflow = {
  id:'local', name:'按需拆分', description:'', hooks:[], root:'lead',
  members:['lead', 'work', 'reviewer'], edges:[['lead', 'work'], ['work', 'reviewer']],
}
const self: Edge = ['work', 'work']

function expectRejected(original: Workflow, library: Definition[], edge: Edge) {
  const result = changeEdge(original, library, ...edge)
  expect(result.error).toBeTruthy()
  expect(result.flow).toEqual(original)
  expect(result.flow.edges).not.toContainEqual(edge)
  const imported = { ...original, edges:[...original.edges, edge] }
  expect(inspectFlow(imported, library).issues.length).toBeGreaterThan(0)
}

const rootURL=(process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href) + '#workflows/'

test('旧目录只迁移一次，保留用户定义、工作流和自定义名称',()=>{
  const oldLibrary=initialWorkers.filter(w=>!['work','reviewer'].includes(w.id)).map(w=>w.id==='lead'
    ? {...w,name:'我的项目主控',delegates:w.delegates.filter(id=>!['work','reviewer'].includes(id))} : w)
  const older=initialFlows.filter(f=>f.id!=='requirement-driven')
  const data=upgradeCatalog({flows:older,workers:oldLibrary},new Date().toISOString())
  const added=data.flows.find(f=>f.id==='requirement-driven')!
  expect(data.workers.find(w=>w.id==='lead')?.name).toBe('我的项目主控')
  expect(data.flows.slice(0,-1)).toEqual(older)
  expect(inspectFlow(added,data.workers).issues).toEqual([])
  expect(data.versions[added.id]).toHaveLength(1)
  expect(data.versions[added.id][0].sample).toBeUndefined()
  expect(upgradeCatalog(data,new Date().toISOString())).toEqual(data)
})

test('编排中修改递归限制，重新加载、对比差异和解除自派发',async({page})=>{
  await page.goto(rootURL+'requirement-driven')
  await page.locator('[data-definition=work]').click()
  const depth=page.getByRole('spinbutton',{name:'最大深度'})
  const save=page.getByRole('button',{name:'应用上限'})
  const loop=page.locator('.dc-wire[data-from=work][data-to=work]')
  await expect(loop).toHaveCount(1)
  await depth.fill('0')
  await expect(save).toBeDisabled()
  await depth.fill('6')
  await page.getByRole('spinbutton',{name:'实例上限'}).fill('29')
  await save.click()
  await page.reload()
  await expect(page.locator('.dc-repeat')).toContainText('深度 6')
  await page.getByRole('button',{name:'查看版本差异'}).click()
  await expect(page.locator('.version-fields')).toContainText('最大深度')
  await expect(page.locator('.version-fields')).toContainText('29')
  await page.getByRole('button',{name:'编排',exact:true}).click()
  if (!await depth.isVisible()) await page.locator('[data-definition=work]').click()
  const selfSwitch=page.getByRole('switch',{name:'当前工作流启用自派发'})
  await selfSwitch.click()
  await expect(loop).toHaveCount(0)
  await selfSwitch.click()
  await expect(loop).toHaveCount(1)
  await page.getByRole('button',{name:'调试',exact:true}).click()
  await expect(page.locator('.wf-pass')).toContainText('3 个定义')
})

test('库中关闭共享的同模板权限，已有自环随即解除，普通边和原节点不丢失',async({page})=>{
  await page.goto(rootURL+'requirement-driven/workers/work')
  await page.getByRole('button',{name:'派发范围'}).click()
  await expect(page.getByRole('spinbutton',{name:'最大深度'})).toHaveValue('4')
  await page.getByRole('switch',{name:'允许同模板自派发'}).click()
  await page.getByRole('button',{name:'保存',exact:true}).click()
  await page.getByRole('button',{name:'编排',exact:true}).click()
  await expect(page.locator('.dc-node')).toHaveCount(3)
  await expect(page.locator('.dc-wire')).toHaveCount(2)
  await expect(page.locator('.dc-wire[data-self]')).toHaveCount(0)
})

test('主控模板可以有显式的有限自环，其他节点仍不能回指主控', () => {
  const allowed = workers.map(w => w.id === 'lead' ? { ...w, delegates:[...w.delegates,w.id] } :
    w.id === 'work' ? { ...w, delegates:[...w.delegates,'lead'] } : w)
  const result = changeEdge({...flow,maxDepth:2},allowed,'lead','lead')
  expect(result.error).toBeUndefined()
  expect(inspectFlow(result.flow,allowed).order).toEqual(['lead','work','reviewer'])
  expectRejected(result.flow,allowed,['work','lead'])
})

test('本地定义可声明自身，实际派发仍须显式连线及权限', () => {
  expect(inspectFlow(flow, workers).issues).toEqual([])
  expect(buildGraph(flow, workers).edges).not.toContainEqual(self)
  const denied = workers.map(w => w.id === 'work' ? { ...w, delegates:['reviewer'] } : w)
  expectRejected({ ...flow, maxDepth:4 }, denied, self)
})

test('数量限制不能替代最大深度，缺少深度或深度非法时拒绝自派发', () => {
  expectRejected({ ...flow, maxWorkers:24 }, workers, self)
  for (const maxDepth of [0, -1, 2.5, Infinity, NaN]) {
    expectRejected({ ...flow, maxDepth, maxWorkers:24 }, workers, self)
  }
})

test('主控位于第零层，深度二允许第一层的 Worker 自派发，无需指定实例上限', () => {
  const original = { ...flow, maxDepth:2 }
  const added = changeEdge(original, workers, ...self)
  expect(added.error).toBeUndefined()
  expect(added.flow.edges).toContainEqual(self)
  expect(added.flow.members).toEqual(original.members)
  const check = inspectFlow(added.flow, workers)
  expect(check.issues).toEqual([])
  expect(check.order).toEqual(['lead', 'work', 'reviewer'])
  expect(check.reachable).toEqual(['lead', 'work', 'reviewer'])
  expect(changeEdge(added.flow, workers, ...self).flow).toEqual(original)
})

test('双方均有派发权限时，无约束的多节点回路仍然无效', () => {
  expectRejected(flow, workers, ['reviewer', 'work'])
})

test('内置需求驱动工作流保留显式自派发，预演和横竖布局均只展示一份定义', () => {
  const sample = initialFlows.find(f => f.id === 'requirement-driven')!
  expect(sample).toMatchObject({root:'lead', maxDepth:4, maxWorkers:24})
  expect(sample.members).toEqual(expect.arrayContaining(['lead', 'work', 'reviewer']))
  expect(sample.edges).toContainEqual(self)
  expect(initialWorkers.find(w => w.id === 'work')?.delegates).toContain('work')
  const check = inspectFlow(sample, initialWorkers)
  expect(check.issues).toEqual([])
  expect(check.order.slice().sort()).toEqual([...new Set(sample.members)].sort())

  const graph = buildGraph(sample, initialWorkers)
  expect(graph.edges.filter(([a,b]) => a === 'work' && b === 'work')).toHaveLength(1)
  expect(graph.columns.flat().sort()).toEqual([...new Set(sample.members)].sort())
  for (const viewport of [{x:1050, y:560}, {x:390, y:680}]) {
    const layout = place(graph.columns, viewport)
    const loops = routes(graph, layout, layout.points).filter(r => r.from === 'work' && r.to === 'work')
    expect(loops).toHaveLength(1)
    const d = loops[0].d
    expect(d).not.toMatch(/NaN|Infinity|undefined/)
    expect(d).toMatch(/^M/i)
    expect(d).toMatch(/[CQAS]/i)
    // Self-arrows can return to a different port without a literal SVG Z.
    const coords = d.match(/-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?/gi)!.map(Number)
    expect(coords.length).toBeGreaterThanOrEqual(6)
    const origin = layout.points.work
    for (const [x,y] of [coords.slice(0,2), coords.slice(-2)]) {
      expect(Math.hypot(x-origin.x, y-origin.y)).toBeLessThan(layout.icon + layout.label + 12)
    }
    expect(new Set(coords).size).toBeGreaterThan(2)
  }
})

test('工作流版本差异保留最大深度和实例上限的旧值与新值', () => {
  const before: WorkflowSnapshot = {
    flow:{...flow, edges:[...flow.edges, self], maxDepth:4, maxWorkers:24},
    version:'1.0.0', at:'2026-12-11T00:00:00Z', note:'', workers,
  }
  const after = {
    ...before, version:'1.0.1', at:'2026-12-12T00:00:00Z',
    flow:{...before.flow, maxDepth:6, maxWorkers:42},
  }
  const fields = compareSnapshots(before, after).flatMap(change => change.fields)
  expect(fields.some(field => /深度|层级/.test(field.label) &&
    String(field.before).includes('4') && String(field.after).includes('6'))).toBe(true)
  expect(fields.some(field => String(field.before).includes('24') && String(field.after).includes('42'))).toBe(true)
})
