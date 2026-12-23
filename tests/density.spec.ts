import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url = pathToFileURL('dist/workbench.html').href
const labels = { compact: '紧凑', standard: '标准', relaxed: '宽松' }
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const density = (page: Page) => page.getByRole('group', { name: '显示密度' })
const height = (page: Page, selector: string) =>
  page.locator(selector).first().evaluate(el => el.getBoundingClientRect().height)

async function choose(page: Page, mode: keyof typeof labels) {
  await button(page, '设置').click()
  const option = density(page).getByRole('button', { name: labels[mode], exact: true })
  await option.click()
  await expect(option).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('html')).toHaveAttribute('data-density', mode)
  await button(page, '关闭对话框').click()
}

test.use({ viewport: { width: 1440, height: 900 } })

test('首次使用默认为标准，紧凑模式收紧侧栏与任务列表，刷新后保留选择', async ({ page }) => {
  await page.goto(url)
  await expect(page.locator('html')).toHaveAttribute('data-density', 'standard')
  const sidebar = await height(page, '.project-run')
  const task = await height(page, '.run-line')
  await choose(page, 'compact')
  expect(await height(page, '.project-run')).toBeLessThan(sidebar)
  expect(await height(page, '.run-line')).toBeLessThan(task)
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-density', 'compact')
  await button(page, '设置').click()
  await expect(density(page).getByRole('button', { name: '紧凑' })).toHaveAttribute('aria-pressed', 'true')
})

test('旧版外观选项缺少密度时使用标准，调整后保留原主题、面板顺序和点阵偏好', async ({ page }) => {
  await page.addInitScript(() => {
    const key = 'workbench.v1.appearance'
    if (!localStorage.getItem(key)) {
      localStorage.setItem(key, JSON.stringify({ theme: 'dark', dots: false, listFirst: true }))
    }
  })
  await page.goto(url)
  await expect(page.locator('html')).toHaveAttribute('data-density', 'standard')
  await button(page, '设置').click()
  await expect(density(page).getByRole('button', { name: '标准' })).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.press('Escape')
  await choose(page, 'relaxed')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-density', 'relaxed')
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expect(page.locator('.workspace-panel').first()).toHaveAttribute('data-panel', 'list')
  await expect(page.locator('.graph-view')).not.toHaveClass(/dotted/)
})

test('宽松模式保持原需求树行高，标准和紧凑逐档收紧主需求与子需求', async ({ page }) => {
  await page.goto(url + '#project/echo')
  const rows = async () => ({
    root: await height(page, '.need-row.root-need'),
    child: await height(page, '.need-row:not(.root-need)'),
  })
  await choose(page, 'relaxed')
  const relaxed = await rows()
  expect(relaxed).toEqual({ root: 58, child: 43 })
  await choose(page, 'standard')
  const standard = await rows()
  await choose(page, 'compact')
  const compact = await rows()
  for (const key of ['root', 'child'] as const) {
    expect(standard[key]).toBeLessThan(relaxed[key])
    expect(compact[key]).toBeLessThan(standard[key])
  }
})

test('缩小会话消息间距时，交付物保留独立预览倍率与内容尺寸', async ({ page }) => {
  await page.goto(url + '#session/voice')
  await button(page, '预览缩放').click()
  await page.getByRole('menuitemradio', { name: '125%', exact: true }).click()
  const gap = () => page.locator('.thread').evaluate(thread => {
    const [first, second] = thread.children
    return second.getBoundingClientRect().top - first.getBoundingClientRect().bottom
  })
  await choose(page, 'relaxed')
  const relaxed = await gap()
  const portrait = await height(page, '.open-contact svg')
  await choose(page, 'compact')
  expect(await gap()).toBeLessThan(relaxed)
  await expect(button(page, '预览缩放')).toContainText('125%')
  await expect(page.locator('.browser-content')).toHaveCSS('zoom', '1.25')
  expect(await height(page, '.open-contact svg')).toBeCloseTo(portrait, 1)
})
