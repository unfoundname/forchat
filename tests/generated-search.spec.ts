import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const composer=(page:Page)=>page.getByRole('textbox',{name:'会话输入框',exact:true})

async function search(page:Page,query:string) {
  await page.keyboard.press('Control+k')
  const input=page.getByLabel('搜索内容')
  await input.fill(query)
  return {input,rows:page.locator('.search-results button')}
}

async function checkFile(page:Page,runId:string,name:string,content:string) {
  const viewer=page.locator('.file-viewer:visible')
  await expect(viewer.locator('.file-view-bar h2')).toHaveText(name)
  await expect(viewer).toContainText(content)
  await expect(page.locator('.thread [data-entry-key="reply/'+runId+'"]')).toBeInViewport()
}

test('组合项目名和文件名搜索 Worker 产物，回到来源回复并保留当前草稿',async({page})=>{
  await page.goto(base+'#session/voice')
  await composer(page).fill('再检查一下窄屏通话栏')
  await button(page,'会话文件').click()
  const name='实现通话面板.md'
  await expect(button(page,'预览 '+name)).toBeVisible()
  const {input,rows}=await search(page,'回声通讯 '+name)
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText('前端开发')
  await expect(rows).toContainText('Worker 产物')
  await input.press('Enter')
  await checkFile(page,'voice',name,'通话面板已接入')
  await expect(composer(page)).toHaveValue('再检查一下窄屏通话栏')
})

test('跨项目同名 Agent 简报按运行区分，后退逐个恢复旧稿、原会话与草稿',async({page})=>{
  await page.goto(base+'#session/voice')
  await composer(page).fill('语音通话的修改还没说完')
  const name='需求简报.md'
  const {rows}=await search(page,name)
  await expect(rows.filter({hasText:'回声通讯 / 语音通话功能接入'})).toHaveCount(1)
  const first=rows.filter({hasText:'研究笔记 / 离线协作资料初稿'})
  await expect(first).toHaveCount(1)
  await expect(first).toContainText('Agent 简报')
  await first.click()
  await expect(page).toHaveURL(/#session\/sources/)
  await checkFile(page,'sources-v1',name,'编写离线协作初稿')
  await expect(composer(page)).toHaveValue('')
  await composer(page).fill('把初稿留作参考')
  const updated=await search(page,name)
  await updated.rows.filter({hasText:'研究笔记 / 离线协作资料整理'}).click()
  await checkFile(page,'sources',name,'整理离线协作资料')
  await expect(composer(page)).toHaveValue('把初稿留作参考')
  await button(page,'后退').click()
  await checkFile(page,'sources-v1',name,'编写离线协作初稿')
  await button(page,'后退').click()
  await expect(page).toHaveURL(/#session\/voice/)
  await expect(composer(page)).toHaveValue('语音通话的修改还没说完')
})

test('全局搜索最终交付，打开对应文件和最终轮次，后退返回原会话',async({page})=>{
  await page.goto(base+'#session/unread')
  await composer(page).fill('未读数还需复测')
  const name='离线协作中的三类编辑问题.md'
  const {rows}=await search(page,name)
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText('最终交付')
  await rows.click()
  await expect(page).toHaveURL(/#session\/sources/)
  await checkFile(page,'sources',name,'一位编辑在火车上写了三条批注')
  await button(page,'后退').click()
  await expect(page).toHaveURL(/#session\/unread/)
  await expect(composer(page)).toHaveValue('未读数还需复测')
})
