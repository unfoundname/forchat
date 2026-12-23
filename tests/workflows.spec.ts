import { expect,test,type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { initialFlows, initialWorkers } from '../src/studio/seeds'
import { inspectFlow } from '../src/studio/flowRules'

const url=pathToFileURL('dist/workbench.html').href+'#workflows/fullstack'
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})

test('所有示例工作流的引用均可到达，具有共享的审查节点',()=>{
  for(const flow of initialFlows)expect(inspectFlow(flow,initialWorkers).issues).toEqual([])
  const full=initialFlows[0]
  expect(full.members.filter(w=>w==='review')).toHaveLength(1)
  expect(full.edges.filter(([,to])=>to==='review').length).toBeGreaterThan(1)
})

test('协助添加工作节点、撤销和重做，本地调试读取新定义',async({page})=>{
  await page.goto(url)
  const input=page.getByRole('textbox',{name:'描述工作流调整'})
  await input.fill('让项目主控派发交付文档')
  await input.press('Enter')
  await expect(page.getByRole('status')).toContainText('交付文档')
  await button(page,'撤销编排').click()
  await button(page,'重做编排').click()
  await page.reload()
  await button(page,'调试').click()
  await page.getByRole('textbox',{name:'测试需求'}).fill('增加屏幕共享功能')
  await button(page,'模拟派发').click()
  await expect(page.locator('.wf-plan')).toContainText('交付文档')
  await expect(page.locator('.wf-plan')).toContainText('增加屏幕共享功能')
})

test('新建工作流可添加派发对象，检查结构，修改 hooks 并保留', async({page})=>{
  await page.goto(url)
  await button(page,'管理工作流').click()
  await page.getByRole('menuitem',{name:'新建工作流'}).click()
  await page.getByRole('textbox',{name:'名称'}).fill('对话界面核查')
  await button(page,'创建').click()
  await button(page,'添加 Worker').click()
  await page.locator('.mod-side .mod-row').filter({hasText:'前端开发'}).click()
  await button(page,'工作流 Hooks').click()
  await page.locator('.mod-side [role=switch]').first().click()
  await page.reload()
  await expect(button(page,'选择工作流')).toContainText('对话界面核查')
  await button(page,'工作流 Hooks').click()
  await expect(page.locator('.mod-side [role=switch]').first()).toHaveAttribute('aria-checked','true')
  await button(page,'调试').click()
  await expect(page.locator('.wf-pass')).toContainText('2 个定义')
})

