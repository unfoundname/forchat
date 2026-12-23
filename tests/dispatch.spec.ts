import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs } from '../src/data/runs'

const sample = pathToFileURL('dist/workbench.html').href
const click = (page: Page, name: string) => page.getByRole('button', { name, exact: true }).click()

test.beforeEach(async ({ page }) => {
  await page.goto(sample)
  await expect(page.locator('.vertex')).toHaveCount(9)
})

test('统一调度入口，按实例状态计数，任务行显示主控动态', async ({ page }) => {
  await expect(page.locator('.navigation')).not.toContainText(/待验收|运行记录/)
  await expect(page.locator('.window-actions button')).toHaveCount(3)
  await expect(page.locator('.caption .lucide-panel-right')).toHaveCount(0)
  await expect(page.locator('.run-section')).not.toContainText('完成度')
  await expect(page.locator('.run-button').first()).toContainText('协调音频与信令联调')
  await expect(page.locator('.legend')).toContainText('运行中 5')
  await page.locator('.tab-review').click()
  await expect(page.locator('.navigation [aria-current=page]')).toHaveText('全局调度')
  await expect(page.locator('.run-items .run-line')).toHaveCount(2)
  await page.locator('.tab-all').click()
  await expect(page.locator('.run-items .run-line')).toHaveCount(runs.length)
})

test('需求、实例与可调整的分栏共享选中项', async ({ page }) => {
  await click(page, '需求视角')
  await page.getByText('接入语音通话', { exact: true }).click()
  await expect(page.locator('#instruction')).toContainText('一对一语音通话')
  const splitter = page.getByRole('separator')
  const start = await splitter.boundingBox()
  await page.mouse.move(start!.x + 5, start!.y + 100)
  await page.mouse.down()
  await page.mouse.move(start!.x - 100, start!.y + 100, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await splitter.boundingBox())!.x).toBeLessThan(start!.x - 65)
  await page.locator('.child-task').first().click()
  await expect(page.locator('#instruction')).toContainText('在聊天工具栏')
  await click(page, 'Worker 视角')
  await expect(page.locator('.vertex[aria-pressed=true]')).toContainText('前端开发')
  await click(page, '后退')
  await expect(page.locator('.details h3')).toHaveText('接入语音通话')
  await click(page, '前进')
  await expect(page.locator('.details h3')).toHaveText('实现通话面板')
  await page.keyboard.press('Escape')
  await expect(page.locator('.companion')).toHaveCount(0)
})

test('搜索直达子需求，按状态、项目与任务切换', async ({ page }) => {
  await page.keyboard.press('Control+k')
  await expect(page.getByRole('textbox')).toBeFocused()
  await page.keyboard.type('test')
  await expect(page.getByText('没有找到匹配的项目或需求')).toBeVisible()
  await page.getByRole('textbox').fill('悬念审查')
  await page.keyboard.press('Enter')
  await expect(page.locator('.details h3')).toHaveText('排查提前泄底')
  await page.locator('.tab-review').click()
  await expect(page.locator('.vertex')).toHaveCount(4)
  await expect(page.locator('.run-button')).toHaveCount(2)
  await click(page, '按项目筛选')
  await page.getByRole('menuitemradio', { name:'回声通讯' }).click()
  await expect(page.locator('.run-button')).toHaveCount(runs.filter(r => r.project==='回声通讯').length)
  await page.locator('.run-button').first().click()
  await expect(page.locator('.run-picker')).toContainText('语音通话功能接入')
  await click(page, '全局调度')
  await expect(page.locator('.run-button')).toHaveCount(runs.filter(r=>r.status==='running').length)
})

test('布局、主题和窗口操作均能还原', async ({ page }) => {
  await click(page, '切换深色')
  await click(page, '设置')
  await click(page, '列表在上')
  await page.getByRole('switch',{name:'显示画布点阵'}).click()
  await page.keyboard.press('Escape')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expect(page.locator('.workspace-panel').first()).toHaveAttribute('data-panel', 'list')
  await expect(page.locator('.graph-view')).not.toHaveClass(/dotted/)
  await click(page, '收起侧栏')
  await click(page, '放大画布')
  await expect(page.locator('.run-section')).toHaveCount(0)
  await click(page, '放大')
  await expect(page.locator('.zoom-percent')).toHaveText('110%')
  await click(page, '适应画布')
  await expect(page.locator('.zoom-percent')).toHaveText('100%')
  await click(page, '退出画布专注模式')
  await click(page, '最大化')
  await click(page, '还原窗口')
  await click(page, '最小化')
  await click(page, '还原全局调度')
  await click(page, '关闭窗口')
  await click(page, '重新打开全局调度')
  await expect(page.getByRole('heading', { name: '全局调度' })).toBeVisible()
})

test('调整窗口及分栏后所有节点可见，动画保持在线路上', async ({ page }) => {
  for (const [width,height] of [[1440,900],[1280,720],[870,740],[390,844],[320,675]]) {
    await page.setViewportSize({width,height})
    for (const opening of [true, false]) {
      if (opening) await page.locator('.vertex').first().click()
      else await click(page, '关闭详情')
      await expect.poll(async () => page.evaluate(() => {
        const rect = document.querySelector('.graph-view')!.getBoundingClientRect()
        const nodes = [...document.querySelectorAll('.vertex')].map(item => item.getBoundingClientRect())
        return nodes.every(node => node.left >= rect.left - 1 && node.right <= rect.right + 1 &&
          node.top >= rect.top - 1 && node.bottom <= rect.bottom + 1)
      })).toBe(true)
    }
    await expect.poll(async () => page.evaluate(() => {
      const dots = [...document.querySelectorAll<SVGCircleElement>('.wire circle')]
      return dots.length > 0 && dots.every(dot => {
        const line = dot.parentElement!.querySelector('path')!
        const matrix = dot.getCTM()!
        const at = { x: matrix.e, y: matrix.f }
        const length = line.getTotalLength()
        for (let i = 0; i <= length + 1; i++) {
          const pos = line.getPointAtLength(i)
          if (Math.hypot(pos.x - at.x, pos.y - at.y) < 2) return true
        }
        return false
      })
    }), { timeout: 1200 }).toBe(true)
  }
})

