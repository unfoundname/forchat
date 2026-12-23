import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs } from '../src/data/runs'

const url = pathToFileURL('dist/workbench.html').href
const echo = url + '#project/echo'
const button = (page:Page,name:string) => page.getByRole('button',{name,exact:true})
const need = (page:Page,title:string) => page.locator('.need-name').filter({hasText:title})
const choose = (page:Page, name:string) => page.getByRole('menuitemradio',{name,exact:true}).click()
const echoRuns = runs.filter(run => run.project === '回声通讯')
const total = echoRuns.reduce((n,run) => n + run.workers.length,0)

test('百项需求按独立主需求、层级和状态浏览', async ({page})=>{
  await page.goto(echo)
  expect(total).toBeGreaterThan(100)
  await expect(page.locator('.root-need')).toHaveCount(echoRuns.length)
  await button(page,'收起所有需求').click()
  await expect(page.locator('.need-row')).toHaveCount(echoRuns.length)
  await button(page,'展开所有需求').click()
  await expect(page.locator('.need-row')).toHaveCount(total)
  await button(page,'按层级展开').click()
  await page.getByRole('menuitem',{name:'展开一级子需求'}).click()
  const level1 = echoRuns.flatMap(r => r.workers.filter(w=>w.parent === r.workers[0].id))
  await expect(page.locator('.need-row')).toHaveCount(level1.length + echoRuns.length)
  await button(page,'按主需求浏览').click()
  await choose(page,'群聊与成员管理')
  await expect(page.locator('.root-need')).toHaveCount(1)
  await expect(page.locator('.need-row')).toHaveCount(31)
  await button(page,'按状态筛选需求').click()
  await choose(page,'运行中')
  // Two of the 22 unfinished running-example tasks now carry explicit errors.
  await expect(page.locator('.stage-running')).toHaveCount(20)
  await button(page,'按状态筛选需求').click()
  await choose(page,'未通过')
  await expect(page.locator('.stage-failed')).toHaveCount(2)
  await expect(need(page,'按角色排序')).toBeVisible()
  await expect(need(page,'合并重复申请')).toBeVisible()
  await button(page,'清除需求筛选').click()
  await expect(page.locator('.root-need')).toHaveCount(echoRuns.length)
})

test('会话可以独立记录多个主需求，选择上级后才新增子需求，刷新后保持归属',async ({page})=>{
  await page.goto(echo)
  await button(page,'新建项目会话').click()
  await button(page,'需求').click()
  const input = page.locator('.compose-box textarea')
  for(const text of ['增加上传进度','提供消息翻译']) {
    await input.fill(text)
    await input.press('Enter')
  }
  await expect(page.locator('.root-need')).toHaveCount(2)
  await need(page,'增加上传进度').click()
  await button(page,'添加子需求').click()
  await input.fill('弱网下显示重试次数')
  await input.press('Enter')
  await expect(page.locator('.need-columns')).toContainText('2 项主需求，1 项子需求')
  await expect(page.locator('.need-row:not(.root-need)')).toContainText('弱网下显示重试次数')
  await page.reload()
  await button(page,'需求').click()
  await button(page,'收起增加上传进度').click()
  await expect(need(page,'弱网下显示重试次数')).toHaveCount(0)
  await expect(need(page,'提供消息翻译')).toBeVisible()
  await button(page,'打开项目 回声通讯').click()
  await expect(page.locator('.root-need')).toHaveCount(echoRuns.length+2)
  await page.getByRole('textbox',{name:'搜索需求'}).fill('弱网下显示重试次数')
  await expect(page.locator('.need-row')).toHaveCount(2)
  await expect(page.locator('.root-need')).toContainText('增加上传进度')
})

test('搜索叶子保留祖先，从文件回到同一需求，切换会话筛选清除不匹配的详情',async ({page})=>{
  await page.goto(echo)
  await page.getByRole('textbox',{name:'搜索需求'}).fill('验证重复提交')
  await expect(page.locator('.need-row')).toHaveCount(4)
  await need(page,'验证重复提交').click()
  await expect(page.locator('.need-path')).toContainText('组织建群流程')
  await expect(page.locator('.need-path')).toContainText('预览群聊名称')
  await page.locator('.need-history button').first().click()
  await expect(page.locator('.diff-head h2')).toContainText('验证重复提交')
  await button(page,'后退').click()
  await expect(page.locator('.need-row.focused')).toContainText('验证重复提交')
  await button(page,'按会话筛选需求').click()
  await choose(page,'语音通话功能接入')
  await expect(page.locator('.need-card')).toHaveCount(0)
  await expect(page.locator('.root-need')).toHaveCount(1)
  await expect(page.locator('.need-row')).toHaveCount(9)
})

test('从项目追加深层子需求，保持来源会话与拓扑互通',async ({page})=>{
  await page.goto(echo+'?section=requirements&need=room-w7')
  await button(page,'在拓扑中定位').click()
  await expect(page.locator('.details h3')).toHaveText('验证重复提交')
  await button(page,'后退').click()
  await button(page,'添加子需求').click()
  await expect(page).toHaveURL(url+'#session/room')
  await expect(page.locator('.parent-ref')).toContainText('验证重复提交')
  await page.locator('textarea').fill('再检查刷新后重复建群')
  await button(page,'发送需求').click()
  await expect(page.locator('.need-row.focused')).toContainText('再检查刷新后重复建群')
  await expect(page.locator('.need-columns')).toContainText('3 项主需求，79 项子需求')
  await button(page,'打开项目 回声通讯').click()
  await page.getByRole('textbox',{name:'搜索需求'}).fill('再检查刷新后重复建群')
  await expect(page.locator('.need-row')).toHaveCount(5)
  await expect(page.locator('.root-need')).toContainText('群聊与成员管理')
})

test('从三次运行的会话快速定位不同交付物，需求树和文件同步切换', async ({page})=>{
  await page.goto(url+'#session/room')
  await button(page,'会话中的运行记录').click()
  await choose(page,'文件传输与断点续传')
  await expect(page.locator('.artifact-link[aria-pressed=true]')).toHaveCount(1)
  await button(page,'需求').click()
  await expect(page.locator('.root-need')).toHaveCount(3)
  await expect(page.locator('.need-columns')).toContainText('3 项主需求，78 项子需求')
  await page.getByRole('textbox',{name:'搜索需求'}).fill('MemberPicker.tsx')
  await need(page,'选择初始成员').click()
  await page.locator('.need-history button').first().click()
  await expect(page.locator('.diff-head h2')).toHaveText('MemberPicker.tsx')
  await expect(page.locator('.need-columns')).toContainText('匹配 1 项')
  await expect(page.locator('.diff-line')).not.toHaveCount(0)
})

test('树与详情在不同宽度和暗色下可看清并选中',async ({page})=>{
  await page.goto(echo+'?section=requirements&need=room-w7')
  await button(page,'切换深色').click()
  for (const [width,height] of [[1440,900],[1180,800],[960,790],[820,760],[390,844],[320,670]]) {
    await page.setViewportSize({width,height})
    await expect(page.locator('.need-name[aria-current=true]')).toBeVisible()
    await expect(page.locator('.need-card h3')).toHaveText('验证重复提交')
    expect(await page.evaluate(() =>
      ['.project-tabs','.tree-tools','.need-scroll','.need-body'].filter(selector=>{
        const el=document.querySelector(selector)!
        return el.scrollWidth>el.clientWidth+2
      })
    ),String(width)).toEqual([])
  }
})

