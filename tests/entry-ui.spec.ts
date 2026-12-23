import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})

test('项目入口有可见文字，新会话打开即可输入，发送后输入框回到底部',async({page})=>{
  await page.goto(base)
  await expect(button(page,'打开项目文件夹')).toHaveText('打开文件夹')
  await button(page,'在回声通讯新建会话').click()
  const input=page.getByLabel('会话输入框',{exact:true})
  await expect(input).toBeFocused()
  await expect(page.locator('.new-thread')).toContainText('回声通讯')
  const footer=page.locator('.compose-box')
  const start=(await footer.boundingBox())!
  await page.keyboard.insertText('你好')
  await expect(input).toHaveValue('你好')
  await page.keyboard.press('Enter')
  await expect(page.locator('.new-thread')).toHaveCount(0)
  await expect(page.locator('.turn')).toContainText('你好')
  await expect.poll(async()=>(await footer.boundingBox())!.y).toBeGreaterThan(start.y+50)
})

test('从当前拓扑直达会话、返回调度和打开待验收交付，不自动验收',async({page})=>{
  await page.goto(base)
  await button(page,'继续对话').click()
  await expect(page).toHaveURL(/#session\/voice$/)
  await expect(page.locator('.session-head h1')).toHaveText('语音通话功能接入')
  await button(page,'后退').click()
  await page.locator('.tab-review').click()
  await button(page,'去验收').click()
  await expect(page).toHaveURL(/#session\/sources$/)
  await expect(button(page,'验收通过')).toBeVisible()
  await expect(button(page,'提出修改')).toBeVisible()
  await button(page,'后退').click()
  await expect(page.locator('.tab-review')).toHaveAttribute('aria-pressed','true')
  await expect(button(page,'去验收')).toBeVisible()
})

test('纯列表模式在新标签进入指定会话，窄屏图例、缩放和会话按钮可见',async({page})=>{
  await page.goto(base)
  await page.locator('.run-button').filter({hasText:'群聊与成员管理'}).click()
  for(const width of [320,375,390,575,900,1280]){
    await page.setViewportSize({width,height:760})
    await expect(button(page,'适应画布')).toBeInViewport({ratio:1})
    await expect(button(page,'继续对话')).toBeInViewport({ratio:1})
    expect(await page.locator('.graph-head').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  }
  await button(page,'调整工作区').click()
  await page.getByRole('menuitemradio',{name:'仅显示列表'}).click()
  await button(page,'继续对话 语音通话功能接入').click({button:'right'})
  await page.getByRole('menuitem',{name:'在新标签页打开',exact:true}).click()
  await expect(page).toHaveURL(/#session\/voice$/)
  await expect(page.locator('.voice-bar')).toBeVisible()
  await expect(page.locator('.work-tabs-strip [role=tab]')).toHaveCount(2)
})
