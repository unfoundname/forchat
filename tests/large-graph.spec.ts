import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs } from '../src/data/runs'

const room = runs.find(run => run.id === 'room')!
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

test.beforeEach(async ({ page }) => {
  await page.goto(process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href)
  await page.locator('.run-button').filter({ hasText: room.title }).click()
  await expect(page.locator('.run-picker')).toContainText(room.title)
  const collapse = button(page, '收起分支')
  if (await collapse.isEnabled()) await collapse.click()
})

test('大拓扑能展开单个分支和全部分支，适应画布后各节点完整且互不重叠', async ({ page }) => {
  const vertices = page.locator('.graph-view .vertex')
  const collapsed = await vertices.count()
  expect(room.workers.length).toBeGreaterThanOrEqual(30)
  expect(collapsed).toBeLessThan(room.workers.length)
  await page.locator('.branch-toggle[aria-expanded=false]').first().click()
  await expect.poll(() => vertices.count()).toBeGreaterThan(collapsed)
  await button(page, '全部展开').click()
  await expect(vertices).toHaveCount(room.workers.length)
  await button(page, '需求视角').click()
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 860 })
    await button(page, '适应画布').click()
    await expect.poll(() => page.locator('.graph-view').evaluate(view => {
      const box = view.getBoundingClientRect()
      const nodes = Array.from(view.querySelectorAll('.vertex'), el => el.getBoundingClientRect())
      return nodes.every((a, i) =>
        a.width > 0 && a.height > 0 &&
        a.left >= box.left - 1 && a.top >= box.top - 1 && a.right <= box.right + 1 && a.bottom <= box.bottom + 1 &&
        nodes.slice(i + 1).every(b => a.right <= b.left + 1 || b.right <= a.left + 1 ||
          a.bottom <= b.top + 1 || b.bottom <= a.top + 1))
    })).toBe(true)
    await expect(vertices).toHaveCount(room.workers.length)
  }
  await button(page, '收起分支').click()
  await expect.poll(() => vertices.count()).toBeLessThan(room.workers.length)
})

test('定位折叠分支内的深层需求后，窄屏仍可看到选中实例及对应详情', async ({ page }) => {
  const depth = (id?: string): number => id ? 1 + depth(room.workers.find(w => w.id === id)?.parent) : 0
  const target = [...room.workers].sort((a,b) => depth(b.id) - depth(a.id))[0]
  await button(page, '定位节点').click()
  await page.getByLabel('查找 Worker 或需求', { exact: true }).fill(target.task)
  await page.locator('.node-result').filter({ hasText: target.task }).first().click()
  await expect(page.locator('.details h3')).toHaveText(target.task)
  await expect(page.locator('.graph-view .vertex[aria-pressed=true]')).toHaveCount(1)
  await page.setViewportSize({ width: 384, height: 860 })
  await expect.poll(() => page.locator('.graph-view').evaluate(view => {
    const box = view.getBoundingClientRect()
    const node = view.querySelector('.vertex[aria-pressed=true]')?.getBoundingClientRect()
    return !!node && box.left >= 0 && box.right <= innerWidth + 1 &&
      node.left >= box.left - 1 && node.right <= box.right + 1 &&
      node.top >= box.top - 1 && node.bottom <= box.bottom + 1
  })).toBe(true)
})
