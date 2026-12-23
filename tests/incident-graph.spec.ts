import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs } from '../src/data/runs'
import { branchLayout,indexBranches,problemProjection } from '../src/topology/branches'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href

test('异常路径只保留真实祖先，不合并同名角色，不因普通等待增加根因',()=>{
  const run=runs.find(item=>item.id==='room')!
  const tree=indexBranches(run.workers)
  const projection=problemProjection(tree,['room-w10','room-w22','room-w10','other-w1'])
  expect([...projection.targets]).toEqual(['room-w10','room-w22'])
  expect(projection.workers.map(w=>w.id)).toEqual(['room-w1','room-w8','room-w10','room-w20','room-w22'])
  for(const size of [{x:320,y:180},{x:1000,y:300}]) {
    const graph=branchLayout(projection.tree,size,new Set(projection.tree.groups),true)
    const expected=new Map(projection.workers.filter(w=>w.parent).map(w=>[w.id,w.parent]))
    expect(graph.vertices.length).toBe(5)
    expect(graph.wires.length).toBe(4)
    expect(new Map(graph.wires.map(w=>[w.worker.id,w.worker.parent]))).toEqual(expected)
    expect(graph.wires.every(w=>!w.d.includes('NaN'))).toBe(true)
  }
  expect(tree.byId.size).toBe(31)
  expect(problemProjection(tree,['other-w1']).targets.size).toBe(0)
})

test('从异常列表聚焦同名 Worker，缩放和折叠与完整拓扑相互独立',async({page})=>{
  const click=(name:string)=>page.getByRole('button',{name,exact:true}).click()
  await page.goto(base)
  await click('异常定位')
  await page.locator('[data-incident-worker="room-w10"] .incident-row').first().click()
  const area=page.locator('.topology')
  const vertex=(id:string)=>area.locator('[data-instance="'+id+'"]')
  await expect(area).toHaveAttribute('data-problem-view','paths')
  await expect(area.locator('.vertex')).toHaveCount(5)
  await expect(area.locator('.vertex[data-problem=true]')).toHaveCount(2)
  await expect(vertex('room-w10')).toHaveAttribute('aria-pressed','true')
  await expect(vertex('room-w10')).toContainText('后端开发 02')
  await expect(vertex('room-w22')).toContainText('后端开发 04')
  await click('定位节点')
  await page.getByRole('textbox',{name:'查找 Worker 或需求'}).fill('未通过')
  await expect(page.locator('.node-result')).toHaveCount(2)
  await page.keyboard.press('Escape')
  await click('下一处异常')
  await expect(vertex('room-w22')).toHaveAttribute('aria-pressed','true')
  await click('完整拓扑')
  await click('全部展开')
  await expect(area.locator('.vertex')).toHaveCount(31)
  await click('放大')
  const zoom=await area.locator('.zoom-percent').textContent()
  await click('仅异常路径')
  await click('缩小')
  await click('完整拓扑')
  await expect(area.locator('.zoom-percent')).toHaveText(zoom!)
  await expect(area.locator('.vertex')).toHaveCount(31)
  await click('仅异常路径')
  for(const width of [390,320,1366]){
    await page.setViewportSize({width,height:width===320?640:760})
    await expect.poll(()=>area.locator('.graph-head').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
    await expect(vertex('room-w22')).toBeInViewport()
  }
})
