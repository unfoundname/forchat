import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { repositories } from '../src/data/repositories'

const branch = 'feat/group-chat'
const echo = repositories.find(repo => repo.project === '回声通讯')!
const changes = echo.branches.find(b => b.name === branch)!.changes
const main = echo.branches.find(b => b.name === 'main')!.commits
const projectURL = pathToFileURL('dist/workbench.html').href + '#project/echo?section=git&branch='
const button = (page:Page, name:string) => page.getByRole('button',{name,exact:true})

test('按目录、需求和列表整理大量变更，保留所有真实变更和需求入口', async ({page}) => {
  await page.goto(projectURL+encodeURIComponent(branch))
  await expect(button(page,'按目录查看')).toHaveAttribute('aria-pressed','true')
  await expect(page.locator('.files .file-row')).toHaveCount(changes.length)
  await button(page,'收起全部分组').click()
  await expect(page.locator('.file-row')).toHaveCount(0)
  await button(page,'展开全部分组').click()
  await expect(page.locator('.file-row')).toHaveCount(changes.length)
  await button(page,'按需求查看').click()
  const group = page.locator('.change-folder').filter({hasText:'组织建群流程'})
  await group.click()
  await expect(page.locator('.file-row').filter({hasText:'MemberPicker.tsx'})).toHaveCount(0)
  await group.click()
  await button(page,'按列表查看').click()
  await expect(page.locator('.change-folder')).toHaveCount(0)
  await button(page,'筛选 Git 记录').click()
  const filter = page.getByRole('textbox',{name:'筛选 Git 记录'})
  await filter.fill('组织建群流程 前端开发 MemberPicker')
  await expect(page.locator('.files .file-row')).toHaveCount(1)
  await button(page,'定位需求 选择初始成员').click()
  await expect(page).toHaveURL(/section=requirements/)
})

test('历史提交按文件、标题、哈希和需求过滤，能展开并选择实际变更文件', async ({page}) => {
  await page.goto(projectURL+'main')
  await expect(page.locator('.commit-row')).toHaveCount(main.length)
  const old = main.at(-1)!
  await button(page,'筛选 Git 记录').click()
  const filter = page.getByRole('textbox',{name:'筛选 Git 记录'})
  await filter.fill(old.hash + ' ' + old.title)
  await expect(page.locator('.commit-row')).toHaveCount(1)
  await page.locator('.commit-row').click()
  await expect(page.locator('.commit-files .file-row')).toHaveCount(old.files.length)
  await page.locator('.commit-files .file-row').last().click()
  await expect(page.locator('.diff-head h2')).toHaveText(old.files.at(-1)!.path.split('/').at(-1)!)
  await filter.fill('不可能存在的文件名')
  await expect(page.locator('.git-empty')).toBeVisible()
  await button(page,'清除筛选').click()
  await expect(page.locator('.commit-row')).toHaveCount(main.length)
  await page.getByRole('button',{name:/较早提交 main/}).click()
  await page.getByRole('menuitemradio',{name:new RegExp(old.hash)}).click()
  await expect(page.locator('.commit-row[aria-pressed=true]')).toContainText(old.title)
})

test('分栏和窄屏中可以筛选、折叠、切换文件视图', async ({page}) => {
  await page.goto(projectURL+encodeURIComponent(branch))
  for (const [width,height] of [[1024,768],[820,710],[390,844],[320,640]]) {
    await page.setViewportSize({width,height})
    await page.locator('.file-row').first().click()
    await button(page,'文件显示方式').click()
    await page.getByRole('menuitemradio',{name:'需求',exact:true}).click()
    await button(page,'筛选 Git 记录').click()
    await page.getByRole('textbox',{name:'筛选 Git 记录'}).fill('入群理由')
    await expect(page.locator('.file-row').filter({hasText:'JoinReason'})).toHaveCount(1)
    await button(page,'关闭筛选').click()
    expect(await page.evaluate(() =>
      ['.panel-list','.git-toolbar','.branch-map','.git-browser','.files'].filter(s => {
        const node = document.querySelector(s)!
        return node.scrollWidth > node.clientWidth + 2
      })
    ),String(width)).toEqual([])
    await button(page,'关闭文件变更').click()
  }
})

test('大批变更按需求和目录筛选，仅提交匹配文件', async ({page}) => {
  await page.goto(projectURL+encodeURIComponent(branch))
  await button(page,'提交').click()
  const modal=page.getByRole('dialog')
  await modal.getByRole('textbox',{name:'提交说明'}).fill('补充建群界面')
  await modal.getByRole('textbox',{name:'筛选待提交文件'}).fill('组织建群流程 src/rooms')
  await expect(modal.getByRole('checkbox')).toHaveCount(2)
  await button(page,'只选匹配项').click()
  await button(page,'清空文件筛选').click()
  await expect(modal.getByRole('checkbox',{checked:true})).toHaveCount(2)
  await button(page,'模拟提交').click()
  await expect(page.locator('.commit-files .file-row')).toHaveCount(2)
  await expect(page.locator('.commit-files')).toContainText('MemberPicker.tsx')
  await button(page,'撤回模拟提交').click()
  await expect(page.locator('.file-row')).toHaveCount(changes.length)
})

