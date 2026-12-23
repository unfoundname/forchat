import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url = pathToFileURL(process.env.PREVIEW_TEST_PATH ?? 'dist/workbench.html').href
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

test('放大预览占满工作区，Esc 还原自定义分栏和通话状态', async ({ page }) => {
  await page.goto(url + '#session/voice')
  const separator = page.getByRole('separator')
  await separator.press('ArrowLeft')
  await expect(separator).toHaveAttribute('aria-valuenow', '51')
  const companion = page.locator('.companion')
  const width = await companion.evaluate(el => el.getBoundingClientRect().width)
  await button(page, '静音').click()
  await button(page, '放大预览').click()
  await expect(page.locator('.primary-pane')).toBeHidden()
  await expect(separator).toBeHidden()
  await expect.poll(() => companion.evaluate(el => el.clientWidth / innerWidth)).toBeGreaterThan(.95)
  await expect(button(page, '取消静音')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('.primary-pane')).toBeVisible()
  await expect(separator).toHaveAttribute('aria-valuenow', '51')
  await expect.poll(() => companion.evaluate(el => el.getBoundingClientRect().width)).toBeCloseTo(width, 0)
  await expect(button(page, '取消静音')).toBeVisible()
})

test('预览地址与历史独立于会话，返回聊天时保留消息和静音状态', async ({ page }) => {
  const voice = url + '#session/voice'
  await page.goto(voice)
  const address = page.getByRole('textbox', { name: '预览地址', exact: true })
  const back = button(page, '预览后退')
  const forward = button(page, '预览前进')
  await expect(back).toBeDisabled()
  await button(page, '静音').click()
  const message = '下周再一起出发'
  await page.getByRole('textbox', { name: '交付物中的消息输入框' }).fill(message)
  await button(page, '发送预览消息').click()
  await address.fill('/photos/mountains')
  await address.press('Enter')
  await expect(address).toHaveValue(/\/photos\/mountains$/)
  await expect(page.getByRole('img', { name: '远山和松林版画' })).toBeVisible()
  await expect(forward).toBeDisabled()
  await back.click()
  await expect(address).toHaveValue(/\/chat$/)
  await expect(button(page, '取消静音')).toBeVisible()
  await expect(page.getByText(message, { exact: true })).toBeVisible()
  await forward.click()
  await expect(address).toHaveValue(/\/photos\/mountains$/)
  await expect(page).toHaveURL(voice)
})

test('预览地址拒绝外部网址且 Esc 恢复本地地址', async ({ page }) => {
  await page.goto(url + '#session/voice')
  const external: string[] = []
  await page.context().route(/^https?:/, route => {
    external.push(route.request().url())
    return route.abort()
  })
  const address = page.getByRole('textbox', { name: '预览地址', exact: true })
  const original = await address.inputValue()
  await address.fill('https://outside.invalid/page')
  await address.press('Enter')
  await page.keyboard.press('Escape')
  await expect(address).toHaveValue(original)
  await expect(button(page, '挂断')).toBeVisible()
  await expect(page).toHaveURL(url + '#session/voice')
  expect(external).toEqual([])
})

test('文档缩放后在窄屏放大和还原时保留倍率且工具栏不溢出', async ({ page }) => {
  await page.setViewportSize({ width: 384, height: 860 })
  await page.goto(url + '#session/harbor')
  const zoom = button(page, '预览缩放')
  await zoom.click()
  await page.getByRole('menuitemradio', { name: '125%', exact: true }).click()
  for (const name of ['放大预览', '还原预览']) {
    await button(page, name).click()
    await expect(zoom).toContainText('125%')
    await expect(page.locator('.reading h2')).toBeVisible()
    await expect.poll(() => page.evaluate(() =>
      ['.artifact', '.preview-bar', '.reading'].every(selector => {
        const el = document.querySelector(selector)!
        return el.scrollWidth <= el.clientWidth + 1
      })
    )).toBe(true)
  }
  await expect(page.locator('.primary-pane')).toBeVisible()
})

test('点选预览页列表和图片导航，放大状态引用到浮动对话并保持预览', async ({ page }) => {
  await page.goto(url + '#session/voice')
  await button(page, '预览页列表').click()
  await page.getByText('林远的资料', { exact: true }).click()
  await page.locator('.preview-contact .picture').click()
  await expect(page.locator('.preview-photo')).toBeVisible()
  await button(page, '放大预览').click()
  await button(page, '引用到会话').click()
  await page.locator('.preview-photo .landscape').click()
  await expect(page.locator('.primary-pane')).toBeHidden()
  await expect(page.getByRole('region',{name:'浮动对话'})).toBeVisible()
  await expect(page.locator('.ref-line')).toContainText('远山和松林版画')
  await expect(page.getByRole('textbox', {name:'会话输入框'})).toBeFocused()
  await button(page,'完整会话').click()
  await expect(page.locator('.primary-pane')).toBeVisible()
  await expect(page.locator('.ref-line')).toContainText('远山和松林版画')
})

test('阅读位置、验收状态和预览历史在放大切换时保持独立', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 710 })
  await page.goto(url + '#session/harbor')
  const article = page.locator('.reading')
  const top = await article.evaluate(el => { el.scrollTop = 110; return el.scrollTop })
  expect(top).toBeGreaterThan(0)
  await button(page,'放大预览').click()
  await page.keyboard.press('Escape')
  await expect.poll(() => article.evaluate(el => el.scrollTop)).toBeCloseTo(top,0)
  await page.goto(url + '#session/unread')
  await button(page,'放大预览').click()
  await button(page,'验收通过').click()
  await button(page,'还原预览').click()
  await expect(page.locator('.preview-bar')).toContainText('已验收')
})


