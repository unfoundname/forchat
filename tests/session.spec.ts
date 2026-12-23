import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url = pathToFileURL('dist/workbench.html').href
const btn = (page: Page, name: string) => page.getByRole('button',{ name, exact: true })

test('预览交互与点选互不干扰，需求原文和引用可查，支持刷新', async ({ page }) => {
  await page.goto(url)
  await page.locator('.project-run').first().click()
  await expect(page).toHaveURL(/#session\/voice$/)
  await expect(btn(page,'验收通过')).toHaveCount(0)
  await btn(page,'静音').click()
  await btn(page,'关闭预览').click()
  await expect(page.locator('.companion')).toBeHidden()
  await btn(page,'打开交付物').click()
  await expect(btn(page,'取消静音')).toBeVisible()
  await btn(page,'引用预览').click()
  await btn(page,'挂断').click()
  await expect(page.locator('.ref-line')).toContainText('语音通话 / 挂断按钮')
  await expect(btn(page,'挂断')).toBeVisible()
  const input = page.getByRole('textbox',{name:'会话输入框'})
  await expect(input).toBeFocused()
  await input.fill('把按钮再放大一点')
  await input.press('Shift+Enter')
  await input.press('Enter')
  await expect(page.locator('.turn')).toContainText('把按钮再放大一点')
  await btn(page,'挂断').click()
  await expect(page.locator('.example-messages')).toContainText('通话时长')
  await btn(page,'发起语音通话').click()
  await expect(btn(page,'静音')).toBeVisible()
  await page.reload()
  await btn(page,'需求').click()
  await page.locator('.record .need-name').click()
  await expect(page.locator('.need-card')).toContainText('挂断按钮')
  await page.locator('.need-name').filter({hasText:'语音通话功能接入'}).click()
  await expect(page.locator('.requirements')).toContainText('紧凑的通话栏')
  await page.getByText('实现通话面板', {exact:true}).click()
  await page.getByText('完善来电交互', {exact:true}).click()
  await btn(page,'在拓扑中定位').click()
  await expect(page.locator('.details h3')).toHaveText('完善来电交互')
  await btn(page,'后退').click()
  await expect(page.locator('.turn')).toContainText('挂断按钮')
})

test('模拟进度答复不计入补充需求',async ({page}) => {
  await page.goto(url + '#session/voice')
  const input = page.getByRole('textbox',{name:'会话输入框'})
  await input.fill('现在进度怎么样？')
  await input.press('Enter')
  await expect(page.locator('.sample-answer')).toContainText('5 个 Worker')
  await input.fill('请把进度提示的位置向上移一点')
  await input.press('Enter')
  await btn(page,'需求').click()
  await expect(page.locator('.record')).toHaveCount(1)
  await expect(page.locator('.record')).toContainText('请把进度提示的位置向上移一点')
})

test('项目新建会话，切换后保存草稿，按内容搜索返回对应会话', async ({page}) => {
  await page.goto(url)
  await page.locator('.folder-line').first().hover()
  await btn(page,'在回声通讯新建会话').click()
  const input = page.getByRole('textbox',{name:'会话输入框'})
  await input.fill('优化文件发送流程')
  await btn(page,'发送需求').click()
  await expect(page.locator('.session-head h1')).toHaveText('优化文件发送流程')
  await input.fill('补充大文件分片')
  await btn(page,'全局调度').click()
  await page.keyboard.press('Control+k')
  await page.getByRole('textbox',{name:'搜索内容'}).fill('优化文件发送')
  await page.keyboard.press('Enter')
  await expect(input).toHaveValue('补充大文件分片')
})

test('待验收任务只在结束后人工验收，验收状态回到全局调度', async ({page}) => {
  await page.goto(url)
  await page.locator('.tab-review').click()
  await page.locator('.run-button').filter({hasText:'未读消息计数修复'}).click()
  await btn(page,'标为已读').click()
  await expect(btn(page,'已读')).toBeVisible()
  await btn(page,'验收通过').click()
  await expect(page.locator('.preview-bar')).toContainText('已验收')
  await btn(page,'全局调度').click()
  await expect(page.locator('.tab-review')).toContainText('1')
  await page.locator('.tab-done').click()
  await expect(page.locator('.run-items')).toContainText('未读消息计数修复')
  await page.reload()
  await expect(page.locator('.tab-review')).toContainText('1')
})

test('在同一会话切换工作流成果，引用文档段落',async ({page}) => {
  await page.goto(url + '#session/harbor')
  await expect(page.locator('.artifact-link')).toHaveCount(2)
  await page.locator('.artifact-link').first().click()
  await expect(page.locator('.reading h2')).toHaveText('守塔人小传')
  await btn(page,'引用预览').click()
  await page.locator('.reading h3').first().click()
  await expect(page.locator('.ref-line')).toContainText('守塔人小传 / 入职')
  await page.locator('.artifact-link').last().click()
  await expect(page.locator('.reading h2')).toHaveText('第二卷大纲初稿')
  await expect(page.locator('.ref-line')).toContainText('守塔人小传 / 入职')
})

test('深浅色、可调分栏以及窄屏下的核心控件保持可见',async ({page}) => {
  await page.goto(url + '#session/voice')
  await btn(page,'切换深色').click()
  const divider = page.getByRole('separator')
  await divider.focus()
  await page.keyboard.press('ArrowLeft')
  await expect(divider).toHaveAttribute('aria-valuenow','51')
  for (const [width,height] of [[1440,900],[1024,768],[820,720],[768,1024],[390,844],[320,640]]) {
    await page.setViewportSize({width,height})
    await expect.poll(async () => page.evaluate(() => {
      const el = (s:string) => document.querySelector(s)!.getBoundingClientRect()
      const visible = ['.hangup','.compose-actions','.session-head','.example-input','.voice-bar','.preview-bar']
        .every(key => {
          const rect = el(key)
          return rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight
        })
      return visible && el('.hangup').right < el('.companion').right &&
        (innerWidth>800 || el('.companion').width===el('.primary-pane').width)
    })).toBe(true)
  }
})

test('桌面和窄屏的分支入口均位于会话输入框上方，可直达对应分支', async ({page}) => {
  for (const [width,height] of [[1440,900],[390,844]]) {
    await page.setViewportSize({width,height})
    await page.goto(url + '#session/unread')
    const branch = page.locator('.session-branch').filter({hasText:'fix/unread-count'})
    await expect(branch).toBeInViewport()
    await expect(page.getByText('本地模拟')).toHaveCount(0)
    const link = await branch.boundingBox()
    const box = await page.locator('.compose-box').boundingBox()
    expect(link!.y + link!.height).toBeLessThanOrEqual(box!.y)
    await branch.click()
    await expect(page.locator('.branch-options')).toContainText('fix/unread-count')
  }
})

