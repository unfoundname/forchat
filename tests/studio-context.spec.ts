import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const studio = (process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href) + '#workflows/fullstack'
const item = (page: Page, label: string) => page.getByRole('menu', { name: '右键菜单' })
  .getByRole('menuitem', { name: new RegExp('^' + label) })

test('画布空白处添加 Worker，节点右键进入共享定义', async ({ page }) => {
  await page.goto(studio)
  await page.locator('.dc-view').click({ button: 'right', position: { x: 5, y: 5 } })
  await item(page, '添加 Worker').click()
  await expect(page.locator('.mod-side')).toContainText('从库中引用')
  await page.getByRole('button', { name: '关闭编排详情' }).click()
  await page.locator('[data-definition="frontend"]').click({ button: 'right' })
  await item(page, '编辑共享定义').click()
  await expect(page.getByRole('textbox', { name: 'Worker 名称' })).toHaveValue('前端开发')
})

test('右键断开派发关系可以通过画布撤销，再通过工作流名称打开管理', async ({page})=>{
  await page.goto(studio)
  const wire=page.locator('.dc-wire[data-from="lead"][data-to="audio"]')
  const point=await wire.evaluate(node=>{
    const path=node as SVGPathElement
    const p=path.getPointAtLength(path.getTotalLength()*.6).matrixTransform(path.getScreenCTM()!)
    return {x:p.x,y:p.y}
  })
  await page.mouse.click(point.x,point.y,{button:'right'})
  await item(page,'断开派发关系').click()
  await expect(wire).toHaveCount(0)
  await page.locator('.dc-view').click({button:'right',position:{x:6,y:7}})
  await item(page,'撤销编排').click()
  await expect(wire).toHaveCount(1)
  await page.locator('.wf-picker').click({button:'right'})
  await item(page,'编辑工作流').click()
  await expect(page.getByRole('dialog',{name:'编辑工作流'})).toBeVisible()
})

test('Worker 库右键复制可取消', async ({ page }) => {
  await page.goto(studio + '/workers')
  await page.locator('.lib-entry').first().click({ button: 'right' })
  await item(page, '复制 Worker').click()
  const dialog = page.getByRole('dialog', { name: '复制 Worker' })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(dialog).toHaveCount(0)
})

test('版本变化右键展开全部差异，趋势图右键查看每日样本', async ({ page }) => {
  await page.goto(studio + '/compare/diff')
  await page.locator('.version-change-title').first().click({ button: 'right' })
  await item(page, '展开全部差异').click()
  await expect(page.locator('.version-change-title[aria-expanded=false]')).toHaveCount(0)
  await expect(page.locator('.version-field').first()).toBeVisible()
  await page.goto(studio + '/compare/flow')
  await page.locator('.analysis-trend').click({ button: 'right' })
  await item(page, '查看每日样本').click()
  await expect(page.locator('.cmp-daily').first()).toBeVisible()
})
