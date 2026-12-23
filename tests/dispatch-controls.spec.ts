import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const command=(p:Page,name:string)=>p.getByRole('menuitem',{name,exact:true})

async function submit(page:Page,body:string) {
  await button(page,'在回声通讯新建会话').click()
  await page.getByRole('textbox',{name:'会话输入框'}).fill(body)
  await button(page,'发送需求').click()
  await expect(page.locator('.turn .run-summary')).toHaveCount(1)
  await button(page,'全局调度').click()
}

test('暂停刷新期间后台仍推进，暂停执行与追加指令则写入本轮记录',async({page})=>{
  await page.clock.install()
  await page.goto(base)
  await submit(page,'修改联系人信息栏')
  const elapsed=page.locator('.run-line.current .elapsed')
  await button(page,'实时更新').click()
  const snapshot=await elapsed.innerText()
  await page.clock.fastForward(8000)
  expect(await elapsed.innerText()).toBe(snapshot)
  await button(page,'已暂停更新').click()
  await expect(elapsed).not.toHaveText(snapshot)
  await button(page,'暂停运行').click()
  await expect(button(page,'恢复运行')).toBeVisible()
  const paused=await elapsed.innerText()
  await page.clock.fastForward(51000)
  await expect(elapsed).toHaveText(paused)
  await button(page,'修改联系人信息栏选项').click()
  await command(page,'追加指令').click()
  await page.getByRole('textbox',{name:'补充指令'}).fill('联系人昵称可以留空')
  await button(page,'发送指令').click()
  await expect(page.locator('.details')).toContainText('联系人昵称可以留空')
  await button(page,'关闭详情').click()
  await button(page,'恢复运行').click()
  await page.clock.fastForward(48000)
  await expect(page.locator('.tab-review')).toHaveAttribute('aria-pressed','true')
})

test('同项目排队可筛选，暂停与停止分别保留状态，旧运行可以重派',async({page})=>{
  await page.clock.install()
  await page.goto(base)
  await submit(page,'修改联系人信息栏')
  await submit(page,'显示联系人头像')
  await button(page,'暂停运行').click()
  await button(page,'更多运行状态').click()
  await page.getByRole('menuitemradio',{name:/排队中/}).click()
  await expect(page.locator('.run-line.current')).toContainText('显示联系人头像')
  await button(page,'显示联系人头像选项').click()
  await command(page,'查看前序运行').click()
  await expect(page.locator('.run-line.current')).toContainText('修改联系人信息栏')
  await button(page,'后退').click()
  for(const width of [320,390,730,850,1440]) {
    await page.setViewportSize({width,height:800})
    for(const selector of ['.run-toolbar','.run-button','.run-items']){
      expect(await page.locator(selector).first().evaluate(e=>e.scrollWidth-e.clientWidth)).toBeLessThanOrEqual(1)
    }
  }
  await button(page,'显示联系人头像选项').click()
  await command(page,'取消排队').click()
  await expect(page.locator('.more-status')).toContainText('已停止')
  await button(page,'重新派发').click()
  await expect(page.locator('.more-status')).toContainText('排队中')
  await button(page,'更多运行状态').click()
  await page.getByRole('menuitemradio',{name:/已暂停/}).click()
  await button(page,'修改联系人信息栏选项').click()
  await command(page,'停止运行').click()
  await page.locator('.tab-running').click()
  await expect(page.locator('.run-line.current')).toContainText('显示联系人头像')
  await expect(button(page,'暂停运行')).toBeVisible()
})

test('静态示例继续预演后生成独立可操作的运行',async({page})=>{
  await page.goto(base)
  await expect(button(page,'暂停运行')).toHaveCount(0)
  await button(page,'语音通话功能接入选项').click()
  await command(page,'继续预演').click()
  await expect(button(page,'暂停运行')).toBeVisible()
  await expect(page.locator('.run-line.current')).toContainText('语音')
  await expect(button(page,'语音通话功能接入选项')).toBeVisible()
})
