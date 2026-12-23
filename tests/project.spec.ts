import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { repositories } from '../src/data/repositories'
import { runs } from '../src/data/runs'
import { compareFile } from '../src/project/changes'

const url = pathToFileURL('dist/workbench.html').href
const project = url + '#project/echo?section=git'
const button = (p:Page, name:string) => p.getByRole('button',{name,exact:true})

test('差异脚本可重建每个版本，提交和修改均可关联同一项目的需求', () => {
  for (const repo of repositories) for (const branch of repo.branches) {
    if (branch.name !== 'main') expect(repo.branches.find(b => b.name === 'main')?.commits.some(c => c.hash === branch.base)).toBe(true)
    for (const patch of [...branch.changes,...branch.commits.flatMap(c => c.files)]) {
      const run = runs.find(r => r.id === patch.runId && r.project === repo.project)
      expect(run?.workers.find(w => w.id === patch.workerId)?.instruction).toBeTruthy()
      const {rows,added,removed} = compareFile(patch)
      expect(added+removed).toBeGreaterThan(0)
      expect(rows.filter(row => row.kind !== 'add').map(row => row.text).join('\n')).toBe(patch.before)
      expect(rows.filter(row => row.kind !== 'remove').map(row => row.text).join('\n')).toBe(patch.after)
    }
  }
})

test('从项目进入需求、拓扑和交付物后返回原处，同一会话两次工作流能分别打开', async ({page}) => {
  await page.goto(url)
  await button(page,'回声通讯').click()
  await expect(page).toHaveURL(url + '#project/echo')
  await page.locator('.need-name').filter({hasText:'实现通话面板'}).click()
  await button(page,'在拓扑中定位').click()
  await expect(page.locator('.details h3')).toHaveText('实现通话面板')
  await button(page,'后退').click()
  await expect(page.locator('.need-card h3')).toHaveText('实现通话面板')
  await button(page,'雾港来信').click()
  await page.locator('.project-tabs button').filter({hasText:'会话'}).click()
  await expect(page.locator('.project-conversations button')).toHaveCount(1)
  await page.locator('.project-tabs button').filter({hasText:'交付物'}).click()
  await expect(page.locator('.outputs button')).toHaveCount(2)
  await page.locator('.outputs button').filter({hasText:'守塔人小传'}).click()
  await expect(page.locator('.reading h2')).toHaveText('守塔人小传')
  await page.locator('.project-run').filter({hasText:'第二卷大纲与人物'}).click()
  await expect(page.locator('.reading h2')).toHaveText('第二卷大纲初稿')
  await button(page,'打开项目 雾港来信').click()
  await expect(page.locator('.repo-title h1')).toHaveText('雾港来信')
  await button(page,'新建项目会话').click()
  await expect(page.locator('.new-thread')).toContainText('雾港来信')
})

test('分支图与提交记录共用选中状态，支持查看干净分支和过滤文件', async ({page}) => {
  await page.goto(project)
  await button(page,'查看分支 fix/unread-count').click()
  await expect(page.locator('.commits .commit-row')).toHaveCount(2)
  await page.locator('.git-toolbar .work-tabs button').first().click()
  await expect(page.locator('.git-empty')).toContainText('没有未提交的变更')
  await button(page,'切换查看的分支').click()
  await page.getByRole('menuitemradio',{name:'feat/voice-call'}).click()
  await button(page,'筛选 Git 记录').click()
  await page.getByRole('textbox',{name:'筛选 Git 记录'}).fill('switchInput')
  await expect(page.locator('.file-row')).toHaveCount(1)
  await page.locator('.file-row').click()
  await expect(button(page,'修改前')).toBeDisabled()
  await expect(page.locator('.file-step')).toHaveCount(0)
  await expect(page.locator('.diff-line.add')).toHaveCount(18)
  await page.getByRole('button',{name:/查看提交 2bd79f1/}).click()
  await expect(page.locator('.commit-row[aria-pressed=true]')).toContainText('接入窗口顶部的通话栏')
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await button(page,'下一个文件').click()
  await page.reload()
  await expect(page.locator('.diff-head h2')).toHaveText('App.tsx')
  await expect(page.locator('.branch-label[aria-pressed=true]')).toContainText('feat/voice-call')
})

test('文件差异、需求、回原会话引用及 Worker 追踪',async ({page}) => {
  await page.goto(url + '#session/voice')
  await page.getByRole('textbox',{name:'会话输入框'}).fill('保留草稿内容')
  await button(page,'feat/voice-call').click()
  await page.locator('.file-row').first().click()
  await expect(page.locator('.diff-line.remove')).toHaveCount(2)
  await expect(page.locator('.diff-line.add')).toHaveCount(7)
  await button(page,'修改前').click()
  await expect(page.locator('.file-lines')).not.toContainText('toggleMute')
  await button(page,'修改后').click()
  await expect(page.locator('.file-lines')).toContainText('toggleMute')
  await button(page,'实现通话面板').click()
  await expect(page.locator('.related-detail')).toContainText('在聊天工具栏')
  await button(page,'定位来源 Worker').click()
  await expect(page.locator('.details h3')).toHaveText('实现通话面板')
  await button(page,'后退').click()
  await button(page,'在会话中讨论').click()
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await expect(page.locator('.ref-line')).toContainText('src/call/CallBar.tsx')
  await expect(page.locator('.compose-box textarea')).toHaveValue('保留草稿内容')
  await button(page,'发送需求').click()
  await button(page,'需求').click()
  await expect(page.locator('.requirements')).toContainText('CallBar.tsx')
  await button(page,'关闭文件变更').click()
  await expect(page.locator('.artifact')).toBeVisible()
})

test('模态框关闭保留差异，讨论另一文件时草稿正文不变、引用切换',async ({page}) => {
  await page.goto(project)
  await page.locator('.file-row').first().click()
  await button(page,'提交').click()
  await page.keyboard.press('Escape')
  await expect(page.locator('dialog')).toHaveCount(0)
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await button(page,'在会话中讨论').click()
  await page.locator('textarea').fill('把这里调紧凑些')
  await button(page,'后退').click()
  await button(page,'下一个文件').click()
  await button(page,'在会话中讨论').click()
  await expect(page.locator('.ref-line')).toContainText('CallBar.css')
  await expect(page.locator('textarea')).toHaveValue('把这里调紧凑些')
})

test('仅在样例中提交选中的文件，刷新后查看和撤回',async ({page}) => {
  await page.goto(project)
  await button(page,'提交').click()
  await button(page,'取消全选').click()
  await page.getByRole('textbox',{name:'提交说明'}).fill('精简通话工具栏')
  await expect(button(page,'模拟提交')).toBeDisabled()
  await page.getByRole('checkbox').filter({hasText:'CallBar.tsx'}).click()
  await button(page,'模拟提交').click()
  await expect(page.locator('.commit-row[aria-pressed=true]')).toContainText('精简通话工具栏')
  await expect(page.locator('.file-step')).toHaveCount(0)
  await page.reload()
  await expect(page.locator('.commit-row')).toHaveCount(4)
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await button(page,'撤回模拟提交').click()
  await expect(page.locator('.file-row')).toHaveCount(5)
  await expect(page.locator('.branch-label[aria-pressed=true]')).not.toContainText('精简通话工具栏')
})

test('四个项目都能展开文件，窄屏与桌面宽度下分栏和控件不横向溢出',async ({page}) => {
  for (const [i, repo] of repositories.entries()) {
    await page.setViewportSize({width:1440,height:900})
    await page.goto(url + '#project/' + repo.id + '?section=git')
    await expect(page.locator('.repo-title h1')).toHaveText(repo.project)
    if (i===1) await button(page,'切换深色').click()
    for (const [width,height] of [[1440,900],[1280,720],[1024,768],[820,720],[384,860],[320,640]]) {
      await page.setViewportSize({width,height})
      await page.locator('.file-row').first().click()
      await expect(page.locator('.diff')).toBeVisible()
      expect(await page.evaluate(() =>
        ['.panel-list','.repo-header','.git-toolbar','.diff','.file-lines','.diff-head','.diff-tools','.diff-footer'].filter(selector => {
          const el = document.querySelector(selector)!
          return el.scrollWidth > el.clientWidth+2
        })
      ), repo.id + ' ' + width).toEqual([])
      await button(page,'关闭文件变更').click()
    }
  }
})

