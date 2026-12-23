import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { initialFlows, initialWorkers } from '../src/studio/seeds'
import { changeFlow, changeWorker, withVersions } from '../src/studio/versions'
import { changeSet } from '../src/analysis/versionDiff'

const studio = (process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href) + '#workflows/'
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

test('版本差异和运行实例可用独立链接打开，刷新保留页签',async({page})=>{
  await page.goto(studio+'fullstack/compare/diff')
  await expect(page.locator('.version-diff')).toBeVisible()
  await button(page,'运行实例').click()
  await expect(page).toHaveURL(studio+'fullstack/compare/run')
  await page.reload()
  await expect(button(page,'运行实例')).toHaveAttribute('aria-pressed','true')
  await page.goto(studio+'fullstack/compare/diff')
  await expect(page.locator('.version-diff')).toBeVisible()
})

async function differences(page: Page) {
  const view = page.locator('.version-diff')
  if (!await view.isVisible()) await button(page, '版本差异').click()
  await expect(view).toBeVisible()
  return view
}

async function expand(page: Page) {
  const all = button(page, '展开全部差异')
  if (await all.isVisible()) await all.click()
  await expect(page.locator('.version-field').first()).toBeVisible()
}

async function pair(page: Page, base: string, target: string) {
  await expect(button(page, '选择基准版本')).toContainText(base)
  await expect(button(page, '选择目标版本')).toContainText(target)
}

test('窄屏按整列翻页，紧凑摘要保留详细说明和首个字段', async ({page}) => {
  await page.setViewportSize({width:390,height:844})
  await page.goto(studio + 'fullstack/compare')
  await expect(page.getByText('左右滑动查看')).toBeVisible()
  await button(page,'下一列指标').click()
  await expect(page.locator('.cmp-pages')).toContainText('2–3 / 3')
  await expect(page.locator('.cmp-table-scroll th button').filter({hasText:'v1.5.0'})).toBeInViewport()
  await button(page,'上一列指标').click()
  await expect(page.locator('.cmp-pages')).toContainText('1–2 / 3')
  await page.setViewportSize({width:320,height:680})
  const view=await differences(page)
  await expect(view.locator('.version-field').first()).toBeInViewport()
  await view.locator('.version-note-toggle').first().click()
  await expect(view.locator('.version-selector p').first()).toBeVisible()
})

test('改名后两版保留各自的本地运行，预演不冒充评测，计数可回到实例', async({page})=>{
  const base=studio.split('#')[0]
  async function send(body:string) {
    await page.goto(base+'#project/echo')
    await button(page,'新建项目会话').click()
    await page.getByRole('textbox',{name:'会话输入框'}).fill(body)
    await button(page,'发送需求').click()
    await expect(page.locator('.turn .run-summary').last()).toBeVisible()
  }
  await send('请用全栈开发处理群聊管理')
  await page.goto(studio+'fullstack')
  await button(page,'管理工作流').click()
  await page.getByRole('menuitem',{name:'编辑工作流'}).click()
  await page.getByRole('textbox',{name:'名称'}).fill('全栈协作')
  await page.getByRole('dialog').getByRole('button',{name:'保存'}).click()
  await expect(button(page,'查看版本差异')).toContainText('v1.5.1')
  await send('请用全栈协作调整群聊功能')
  await page.goto(studio+'fullstack/compare')
  await expect(page.locator('.cmp-no-data')).toContainText('暂无评测样本')
  await expect(page.locator('.cmp-legend')).not.toContainText('v1.5.1')
  await button(page,'运行实例').click()
  await expect(page.locator('.cmp-run').first()).toContainText('全栈协作 v1.5.1')
  await expect(page.locator('.cmp-run').nth(1)).toContainText('全栈开发 v1.5.0')
  await differences(page)
  await expect(button(page,'查看 v1.5.0 的运行')).toContainText('1 次本地运行')
  await expect(button(page,'查看 v1.5.1 的运行')).toContainText('1 次本地运行')
  await button(page,'查看 v1.5.0 的运行').click()
  await page.locator('.version-run-list button').click()
  await expect(page.locator('.run-picker')).toContainText('请用全栈开发处理群聊管理')
})

test('迁移保留旧配置，不生成空版本。撤销共享派发权限可追踪原连线和新增快照。',()=>{
  const at = new Date().toISOString()
  const edited = {...initialFlows[0],hooks:['保留本地挂钩']}
  const previous = withVersions({flows:[edited],workers:initialWorkers},at)
  const local = previous.versions.fullstack.at(-1)!
  expect(local.version).toBe('1.5.1')
  expect(local.sample).toBeUndefined()
  expect(local.flow.hooks).toEqual(['保留本地挂钩'])
  expect(changeFlow(previous,edited,at).versions.fullstack).toHaveLength(4)
  const lead = initialWorkers.find(w=>w.id===edited.root)!
  const updated = changeWorker(previous,{...lead,delegates:lead.delegates.filter(w=>w!=='audio')},at)
  const next = updated.versions.fullstack.at(-1)!
  expect(next.version).toBe('1.5.2')
  expect(next.workflowId).toBe('fullstack')
  expect(next.previousVersion).toBe(local.version)
  expect(next.revisionId).not.toBe(local.revisionId)
  expect(next.previousRevisionId).toBe(local.revisionId)
  expect(next.server).toBeUndefined()
  expect(next.sample).toBeUndefined()
  expect(local.flow.edges).toContainEqual(['lead','audio'])
  expect(next.flow.edges).not.toContainEqual(['lead','audio'])
  const report = changeSet(local,next)
  expect(report).toMatchObject({workflow_id:'fullstack',base_version:'1.5.1',new_version:'1.5.2',kind:'patch'})
  expect(report.diff).toContain('项目主控 派发给 音频处理')
})

test('同一工作流可任选两版，交换后原提示词和新提示词互换', async ({page}) => {
  await page.goto(studio + 'fullstack/compare')
  await expect(page.locator('.analysis-trend')).toBeVisible()
  const view = await differences(page)
  await pair(page, '1.4.0', '1.5.0')
  await expand(page)
  const old = view.locator('.version-field .version-old')
  const next = view.locator('.version-field .version-new')
  await expect(old.filter({hasText:'先对齐页面与接口约定'})).toBeVisible()
  await expect(next.filter({hasText:'从会话中提取用户要完成的事'})).toBeVisible()
  await expect(view).toContainText('归档前检查文件名')
  await expect(view).toContainText('交付前汇总测试结果')
  await button(page, '选择基准版本').click()
  await page.getByRole('menuitemradio', {name:/1\.3\.0/}).click()
  await pair(page, '1.3.0', '1.5.0')
  await expand(page)
  await expect(old.filter({hasText:'按页面和接口拆分任务'})).toBeVisible()
  await button(page, '对调版本').click()
  await pair(page, '1.5.0', '1.3.0')
  await expand(page)
  await expect(next.filter({hasText:'按页面和接口拆分任务'})).toBeVisible()
  await expect(old.filter({hasText:'从会话中提取用户要完成的事'})).toBeVisible()
})

test('从编排直接查看自动保存的新增引用，历史配置刷新后可追溯', async ({page}) => {
  await page.goto(studio + 'fullstack')
  const command = page.getByRole('textbox', {name:'描述工作流调整'})
  await command.fill('让项目主控派发交付文档')
  await command.press('Enter')
  await expect(page.locator('[data-definition="docs"]')).toBeVisible()
  await button(page, '查看版本差异').click()
  await expect(page).toHaveURL(/#workflows\/fullstack\/compare$/)
  await pair(page, '1.5.0', '1.5.1')
  await page.reload()
  const view = await differences(page)
  await pair(page, '1.5.0', '1.5.1')
  await expect(view.locator('.version-change').filter({hasText:'交付文档'}).first()).toBeVisible()
  await expect(view.locator('.version-source').last()).toContainText('源自 v1.5.0')
  await expand(page)
  await expect(view.locator('.version-new').filter({hasText:'交付文档'}).first()).toBeVisible()
  await expect(view).toContainText('本地版本暂无统计样本')
  await button(page,'工作流版本').click()
  await expect(page.locator('.cmp-no-data')).toContainText('v1.5.1 暂无样本')
  await expect(page.locator('.cmp-legend')).not.toContainText('v1.5.1')
})

test('保存共享 Worker 会更新所有引用工作流，但不污染旧快照和无关工作流', async ({page}) => {
  const addition = '提交前核验窄屏触控目标尺寸'
  await page.goto(studio + 'fullstack/workers/frontend')
  const command = page.getByRole('textbox', {name:'协助调整配置'})
  await command.fill('追加提示词 ' + addition)
  await command.press('Enter')
  await button(page, '保存').click()
  await expect(button(page, '保存')).toBeDisabled()
  for (const id of ['fullstack','optimize']) {
    await page.goto(studio + id + '/compare')
    await expect(button(page,'选择工作流')).toContainText(id === 'fullstack' ? '全栈开发' : '前端优化')
    const view = await differences(page)
    await pair(page, '1.5.0', '1.5.1')
    await expand(page)
    await expect(view.locator('.version-old').filter({hasText:addition})).toHaveCount(0)
    await expect(view.locator('.version-new').filter({hasText:addition})).toBeVisible()
  }
  await page.goto(studio + 'novel/compare')
  await expect(button(page,'选择工作流')).toContainText('小说创作')
  await differences(page)
  await pair(page, '1.4.0', '1.5.0')
})

test('新建工作流没有虚构的趋势，加入 Worker 后仍可比较配置', async ({page}) => {
  await page.goto(studio + 'fullstack')
  await button(page,'管理工作流').click()
  await page.getByRole('menuitem',{name:'新建工作流'}).click()
  await page.getByRole('textbox',{name:'名称'}).fill('独立验收流程')
  await button(page,'创建').click()
  await button(page,'添加 Worker').click()
  await page.locator('.mod-side .mod-row').filter({hasText:'前端开发'}).click()
  await button(page,'分析与比较').click()
  await expect(page.locator('.mod-empty')).toContainText('还没有版本样本')
  await expect(page.locator('.analysis-trend')).toHaveCount(0)
  const view = await differences(page)
  await expand(page)
  await expect(view.locator('.version-change').filter({hasText:'前端开发'}).first()).toBeVisible()
})
