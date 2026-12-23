import {test,expect,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'
import {revisionIndex} from '../src/session/revisions'
import {runs,type Run} from '../src/data/runs'
import type {Turn} from '../src/session/model'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const review=base+'#project/notes?section=artifacts&compare=sources-v1%2Csources'
const openMenu=(p:Page)=>button(p,'此版后续修改').click()
test('对同一版本的多个修改、未确认提议及重试都能回到各自原文',async({page})=>{
  await page.clock.install()
  await page.goto(review)
  const input=page.getByLabel('版本修改要求')
  for(const body of ['补充多人同时编辑的案例','说明历史记录的保留时间','先记录：移动端需要离线提示']) {
    await input.fill(body)
    await button(page,'发送版本反馈').click()
    await expect(input).toHaveValue('')
  }
  await page.reload()
  await openMenu(page)
  const rows=page.getByRole('menuitem')
  await expect(rows).toHaveCount(3)
  await expect(rows.first()).toContainText('运行中')
  await expect(rows.nth(1)).toContainText('排队中')
  await expect(rows.last()).toContainText('待确认')
  await rows.nth(1).click()
  await expect(page.locator('.run-progress h2')).toContainText('说明历史记录的保留时间')
  await button(page,'撤回排队').click()
  await button(page,'重试原需求').click()
  await button(page,'后退').click()
  await openMenu(page)
  await expect(rows).toHaveCount(3)
  await rows.last().click()
  await expect(page.locator('.pending-task')).toContainText('移动端需要离线提示')
  const history=button(page,'查看后续修改 离线协作资料整理')
  await history.click()
  await expect(rows).toHaveCount(3)
  await rows.first().click()
  await expect(page.locator('.run-progress h2')).toHaveText('补充多人同时编辑的案例')
  await page.clock.fastForward(100000)
  await history.click()
  await expect(rows.first()).toContainText('待验收')
  await expect(rows.nth(1)).toContainText('待验收')
  await expect(rows.last()).toContainText('待确认')
  await page.keyboard.press('Escape')
  await button(page,'后退').click()
  await page.setViewportSize({width:320,height:680})
  await expect(button(page,'此版后续修改')).toBeVisible()
  expect(await page.locator('.dr-target').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
})

test('未绑定同一会话的运行或其他项目的消息不能进入本版反馈列表',()=>{
  const parent=runs[0]
  const child:Run={...parent,id:'child',revisionOf:parent.id,submittedAt:1}
  const other:Turn={id:'other',body:'其他工作区',runId:'child',revise:parent.id}
  const map=revisionIndex([{id:'session-a',title:'A',project:parent.project,runIds:[parent.id]},
    {id:'session-b',title:'B',project:'其他',runIds:['child']}],{'session-b':[other]},[parent,child])
  expect(map.has(parent.id)).toBe(false)
})
