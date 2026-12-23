import {test,expect,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const review=base+'#project/notes?section=artifacts&compare=sources-v1%2Csources'
const input=(p:Page)=>p.getByLabel('版本修改要求')
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})

test('两个窗口分开编辑同一项目两版意见，同版分歧保留原文，解决后发送到原版本',async({page,context})=>{
  const other=await context.newPage()
  await Promise.all([page.goto(review),other.goto(review)])
  await page.locator('.dm-head[data-run-id="sources-v1"]').click()
  await input(page).fill('旧版增加排查依据')
  await input(other).fill('新版补交付清单')
  await other.locator('.dm-head[data-run-id="sources-v1"]').click()
  await expect(input(other)).toHaveValue('旧版增加排查依据')
  await expect(page.getByRole('region',{name:'跨窗口编辑'})).toHaveCount(0)
  await input(other).fill('旧版单独补一段实验方法')
  await expect(button(page,'比较版本')).toBeVisible()
  await button(page,'发送版本反馈').click()
  await expect(page.locator('.copy-content')).toContainText(['旧版增加排查依据','旧版单独补一段实验方法'])
  expect(await page.evaluate(()=>localStorage.getItem('workbench.v1.feedback'))).toBeNull()
  await button(page,'保留本窗口').click()
  await button(page,'交换前两版').click()
  await button(page,'发送版本反馈').click()
  const item=await page.evaluate(()=>JSON.parse(localStorage.getItem('workbench.v1.feedback')!).sources.at(-1))
  expect(item.body).toBe('旧版增加排查依据')
  expect(item.execution.revisionOf).toBe('sources-v1')
  await page.locator('.dm-head[data-run-id="sources"]').click()
  await expect(input(page)).toHaveValue('新版补交付清单')
})

test('旧版项目草稿按交付物恢复，清空后刷新不会再次导入',async({page})=>{
  await page.goto(base)
  await page.evaluate(()=>localStorage.setItem('workbench.v1.review-drafts.notes',JSON.stringify({
    'sources-v1':{text:'旧稿仍应保留'},sources:{text:'来自旧存储的修改意见'},
  })))
  await page.goto(review)
  await expect(input(page)).toHaveValue('来自旧存储的修改意见')
  await input(page).clear()
  await page.reload()
  await expect(input(page)).toHaveValue('')
  await page.locator('.dm-head[data-run-id="sources-v1"]').click()
  await expect(input(page)).toHaveValue('旧稿仍应保留')
})
