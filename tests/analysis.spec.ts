import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const url=pathToFileURL('dist/workbench.html').href+'#compare'
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
test('比较三版本、切换指标和时间窗口，检查样本与导出',async({page})=>{
  await page.goto(url)
  await expect(page).toHaveURL(/#workflows\/fullstack\/compare$/)
  await expect(page.locator('.cmp-item')).toHaveCount(3)
  await button(page,'统计时段').click()
  await page.getByRole('menuitemradio',{name:'近 7 天'}).click()
  await button(page,'趋势指标').click()
  await page.getByRole('menuitemradio',{name:'成功率',exact:true}).click()
  await expect(page.locator('.cmp-body tbody tr[data-current=true]')).toContainText('个百分点')
  await button(page,'查看每日样本').click()
  await expect(page.locator('.cmp-daily')).toHaveCount(8)
  await button(page,'关闭样本').click()
  const download=page.waitForEvent('download')
  await button(page,'导出 CSV').click()
  expect((await download).suggestedFilename()).toContain('工作流')
})
test('对比 Worker 和运行实例，包括添加移除和返回拓扑',async({page})=>{
  await page.goto(url)
  await button(page,'Worker').click()
  await button(page,'添加对比').click()
  await page.locator('.cmp-choices').getByRole('button',{name:'回归测试',exact:true}).click()
  await expect(page.locator('.cmp-item')).toHaveCount(4)
  await page.locator('.cmp-item .icon-button').first().click()
  await expect(page.locator('.cmp-item')).toHaveCount(3)
  await button(page,'运行实例').click()
  await page.locator('.cmp-run').nth(1).click()
  await expect(page.locator('.run-picker')).toContainText('群聊与成员管理')
})
