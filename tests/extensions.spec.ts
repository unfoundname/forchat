import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'
const url=pathToFileURL('dist/workbench.html').href+'#plugins'
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
test('浏览器事件能分派多个工作流并生成知识记录',async({page})=>{
  await page.goto(url)
  await expect(page.getByRole('heading',{name:'插件',exact:true})).toBeVisible()
  await expect(button(page,'已安装')).toHaveAttribute('aria-pressed','true')
  await button(page,'触发器').click()
  await button(page,'模拟事件').click()
  await button(page,'测试触发').click()
  await expect(page.locator('.ext-match')).toHaveCount(2)
  await expect(page.locator('.ext-detail')).toContainText('文献整理')
  await page.getByRole('button',{name:'查看知识记录'}).first().click()
  await expect(page.locator('.memory-sheet')).toContainText('研究笔记')
  await page.reload()
  await expect(page.locator('.memory-sheet')).toBeVisible()
})
test('停用插件阻止规则，新增的触发器保存在本机',async({page})=>{
  await page.goto(url)
  await page.locator('.ext-plugin [role=switch]').first().click()
  await button(page,'触发器').click()
  await button(page,'模拟事件').click()
  await button(page,'测试触发').click()
  await expect(page.locator('.ext-match').first()).toContainText('插件已停用')
  await button(page,'新建触发器').click()
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('名称').fill('按主题整理')
  await dialog.getByLabel('匹配词').fill('文章')
  await button(page,'保存').click()
  await page.reload()
  await expect(page.locator('.ext-rule').first()).toContainText('按主题整理')
})

