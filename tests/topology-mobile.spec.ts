import { expect, test, type Locator, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url = process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const percent = async (el: Locator) => parseFloat(await el.innerText())

async function visibleNodes(canvas: Locator, selector: string) {
  await expect.poll(() => canvas.evaluate((view, nodes) => {
    const box = view.getBoundingClientRect()
    const panel = view.closest('.primary-pane')!.getBoundingClientRect()
    const items = Array.from(view.querySelectorAll(nodes))
    return items.length > 0 && items.every(el => {
      const item = el.getBoundingClientRect()
      return item.width > 0 && item.left >= box.left - 1 && item.right <= box.right + 1 &&
        item.top >= Math.max(panel.top, box.top) - 1 && item.bottom <= Math.min(panel.bottom, box.bottom) + 1
    })
  }, selector)).toBe(true)
}

for (const [width, height] of [[320, 640], [390, 844]]) {
  test('短分栏保持运行节点和图例可见，宽度 ' + width, async ({ page }) => {
    await page.setViewportSize({width,height})
    await page.goto(url)
    await expect(page.locator('.run-button').first()).toBeInViewport({ratio: 1})
    await page.locator('.vertex').first().click()
    await expect(page.locator('.details')).toBeVisible()
    await visibleNodes(page.locator('.graph-view'), '.vertex')
    await expect(page.locator('.legend')).toBeInViewport({ratio: 1})
    expect(await percent(page.locator('.zoom-percent'))).toBeGreaterThanOrEqual(95)
  })
}

test('窄屏展开所有 Worker 从主控开始，主动适应后点击深层实例恢复可读的字号', async ({ page }) => {
  await page.setViewportSize({width:390,height:844})
  await page.goto(url)
  await page.locator('.run-button').filter({hasText:'群聊与成员管理'}).click()
  await button(page, '全部展开').click()
  const canvas = page.locator('.graph-view')
  await visibleNodes(canvas, '.branch-entry[data-tier="0"]')
  await button(page, '适应画布').click()
  await visibleNodes(canvas, '.vertex')
  await canvas.locator('.vertex').nth(16).click()
  await expect(page.locator('.details')).toBeVisible()
  await visibleNodes(canvas, '.vertex[aria-pressed=true]')
  await expect.poll(() => percent(page.locator('.zoom-percent'))).toBeGreaterThanOrEqual(95)
})

test('窄屏编排查看派发配置时聚焦所点节点，适应画布后仍可选择其他层级', async ({ page }) => {
  await page.setViewportSize({width:320,height:640})
  await page.goto(url + '#workflows/fullstack')
  const canvas = page.locator('.dc-view')
  await canvas.locator('[data-definition=audio]').click()
  await expect(page.locator('.wf-worker')).toContainText('音频处理')
  await visibleNodes(canvas, '[aria-pressed=true]')
  const zoom = page.locator('.dc-percent')
  expect(await percent(zoom)).toBeGreaterThanOrEqual(95)
  await button(page, '适应画布').click()
  await visibleNodes(canvas, '.dc-node')
  expect(await percent(zoom)).toBeLessThan(80)
  await canvas.locator('[data-definition=qa]').click()
  await expect(page.locator('.wf-worker')).toContainText('回归测试')
  await visibleNodes(canvas, '[aria-pressed=true]')
  await expect.poll(() => percent(zoom)).toBeGreaterThanOrEqual(95)
})
