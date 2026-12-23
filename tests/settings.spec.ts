import {test,expect,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'
import {mentions} from '../src/studio/assist'
import {initialWorkers} from '../src/studio/seeds'
const base=pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
test('设置影响会话发送和预览，刷新后保留',async({page})=>{
  await page.goto(base+'#settings')
  await page.getByRole('dialog').getByText('会话',{exact:true}).click()
  await button(page,'Ctrl + Enter').click()
  await page.getByRole('switch',{name:'进入会话时打开交付物'}).click()
  await page.getByLabel('默认预览大小').selectOption('125')
  await button(page,'关闭对话框').click()
  await page.goto(base+'#session/voice')
  await page.reload()
  await expect(page.locator('.companion')).not.toBeVisible()
  await button(page,'打开交付物').click()
  await expect(page.locator('.browser-zoom')).toContainText('125%')
  const input=page.getByLabel('会话输入框')
  await input.fill('测试提交')
  await input.press('Enter')
  await expect(page.locator('.turn')).toHaveCount(0)
  await input.press('Control+Enter')
  await expect(page.locator('.turn')).toHaveCount(1)
})
test('修改默认模型只影响后续创建的定义',async({page})=>{
  await page.goto(base+'#workers')
  await expect(button(page,'新建 Worker')).toBeVisible()
  await page.keyboard.press('Control+,')
  await page.locator('.settings-menu').getByText('模型').click()
  await page.getByLabel('默认模型').selectOption('推理模型')
  await button(page,'关闭对话框').click()
  await button(page,'新建 Worker').click()
  await page.getByRole('dialog').getByLabel('名称').fill('新建校验成员')
  await button(page,'创建').click()
  await expect(button(page,'选择模型')).toHaveText('推理模型')
})
test('复制草稿取当前编辑值，识别相近名称时只匹配指定对象',async({page})=>{
  const original=initialWorkers[1]
  const copy={...original,id:'copied',name:original.name+' 副本'}
  expect(mentions([original,copy],'移除前端开发 副本')).toEqual([copy])
  await page.goto(base+'#workers/frontend')
  await page.getByLabel('系统提示词',{exact:true}).fill('保留临时说明')
  await button(page,'复制 Worker').click()
  await button(page,'创建').click()
  await expect(page.getByLabel('系统提示词',{exact:true})).toHaveValue('保留临时说明')
})
test('切换规则开关不会触发提交，取消不保留修改',async({page})=>{
  await page.goto(base+'#plugins/rules')
  await page.locator('.ext-rule .icon-button').first().click()
  const dialog=page.getByRole('dialog')
  await dialog.getByRole('switch').first().click()
  await dialog.getByRole('switch').last().click()
  await expect(dialog).toBeVisible()
  await button(page,'取消').click()
  await expect(page.locator('.ext-rule [role=switch]').first()).toHaveAttribute('aria-checked','true')
})

