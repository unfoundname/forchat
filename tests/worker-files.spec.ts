import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url = pathToFileURL('dist/workbench.html').href
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

test('主控文件区打开对应的需求简报，返回后可继续查看子需求的变更', async ({ page }) => {
  await page.goto(url)
  await page.locator('.vertex').filter({ hasText: '项目主控' }).click()
  const details = page.locator('.details')
  await expect(details.locator('#instruction')).toContainText('一对一语音通话')
  await expect(details.locator('.execution-checks')).toHaveCount(0)
  await button(page, '文件').click()
  await expect(details.getByRole('region', { name: 'Worker 产出' })).toContainText('暂未交付文件')
  await button(page, '预览 需求简报.md').click()
  await expect(page.locator('.file-report')).toContainText('一对一语音通话')
  await button(page, '关闭文件预览').click()
  await expect(button(page, '文件')).toHaveAttribute('aria-pressed', 'true')
  const git = details.getByRole('region', { name: 'Git 变更' })
  await expect(git).toContainText('含子需求')
  await git.getByRole('button').filter({ hasText: 'CallBar.tsx' }).filter({ hasText: '未提交' }).click()
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await expect(page.locator('.file-location')).toContainText('feat/voice-call')
})

test('完成的 Worker 可预览交付报告，窄屏能切回执行记录并追溯已提交文件', async ({ page }) => {
  await page.goto(url)
  await button(page, '切换深色').click()
  await page.locator('.vertex').filter({ hasText: '前端开发' }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  await button(page, '文件').click()
  await button(page, '预览 实现通话面板.md').click()
  await expect(page.locator('.file-report')).toContainText('通话面板已接入')
  await page.keyboard.press('Escape')
  await button(page, '执行').click()
  await expect(page.locator('#instruction')).toContainText('在聊天工具栏')
  await button(page, '文件').click()
  const changes = page.locator('.worker-patch')
  await changes.filter({ hasText: 'CallBar.tsx' }).filter({ hasText: '2bd79f1' }).click()
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await expect(page.locator('.file-location')).toContainText('2bd79f1')
})

test('新会话派发后，主控可查验收条件并逐个读取本次收到的附件', async ({ page }) => {
  await page.goto(url + '#project/echo')
  await button(page, '新建项目会话').click()
  const attachments = [
    { name: '通话栏.txt', text: '通话栏固定在顶部' },
    { name: '静音说明.txt', text: '切换设备保留静音' },
  ]
  await page.locator('.compose-box input[type=file]').setInputFiles(
    attachments.map(({ name, text }) => ({ name, mimeType: 'text/plain', buffer: Buffer.from(text) }))
  )
  await expect(page.locator('.compose-box .attachment-open')).toHaveCount(2)
  await page.getByRole('textbox', { name: '会话输入框' }).fill('接入双向语音通话')
  await button(page, '发送需求').click()
  await page.locator('.turn').getByRole('button', { name: '查看拓扑' }).click()
  await page.locator('.vertex').filter({ hasText: '项目主控' }).click()
  const checks = page.locator('.execution-checks')
  await expect(checks.locator('li').first()).toBeVisible()
  await checks.locator('summary').click()
  await expect(checks.locator('li').first()).toBeHidden()
  await button(page, '文件').click()
  const uploads = page.getByRole('region', { name: '用户附件' })
  await expect(uploads.locator('.attachment-open')).toHaveCount(2)
  for (const { name, text } of attachments) {
    await uploads.getByRole('button', { name: '预览 ' + name, exact: true }).click()
    await expect(page.locator('.file-plain')).toHaveText(text)
    await button(page, '关闭文件预览').click()
  }
})
