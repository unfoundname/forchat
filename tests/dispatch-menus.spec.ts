import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const url=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const right={button:'right'} as const
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const choose=(p:Page,name:string)=>p.getByRole('menuitem',{name,exact:true}).click()

test('右键调度行、画布和节点不会误选，菜单操作针对点击对象', async ({page})=>{
  await page.goto(url)
  const row=page.locator('.run-button').filter({hasText:'群聊与成员管理'})
  await row.click(right)
  await expect(row).toHaveAttribute('aria-pressed','false')
  await choose(page,'查看同项目运行')
  await expect(page.locator('.project-select')).toContainText('回声通讯')
  await button(page,'全局调度').click()
  const graph=page.locator('.graph-view')
  await graph.click({...right,position:{x:5,y:5}})
  await choose(page,'需求视角')
  const node=graph.locator('.vertex').filter({hasText:'实现通话面板'})
  await node.click(right)
  await expect(node).toHaveAttribute('aria-pressed','false')
  await expect(page.locator('.details')).toHaveCount(0)
  await choose(page,'查看执行详情')
  await expect(page.locator('.details h3')).toHaveText('实现通话面板')
  await page.locator('#instruction').click(right)
  await choose(page,'查看 Worker 文件')
  const patch=page.locator('.worker-patch').filter({hasText:'CallBar.tsx'}).filter({hasText:'未提交'})
  await patch.click(right)
  await choose(page,'查看文件差异')
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
})

test('Worker 详情可保留多个文件，拖动排序不切页，重复打开复用标签', async ({page})=>{
  await page.goto(url)
  await page.locator('.vertex').filter({hasText:'前端开发'}).click()
  await button(page,'文件').click()
  const tabs=page.getByRole('tablist',{name:'Worker 文件标签'})
  const tab=(name:string)=>tabs.getByRole('tab',{name,exact:true})
  const first='需求简报.md', second='实现通话面板.md'
  for (const name of [first,second,first]) {
    await button(page,'预览 '+name).click()
    await expect(tab(name)).toHaveAttribute('aria-selected','true')
    await expect(page.locator('.file-viewer:visible .file-view-bar h2')).toHaveText(name)
    await tab('需求详情').click()
  }
  await expect(tabs.getByRole('tab')).toHaveCount(3)
  const a=(await tab(first).boundingBox())!
  const b=(await tab(second).boundingBox())!
  await page.mouse.move(b.x+16,b.y+12)
  await page.mouse.down()
  await page.mouse.move(a.x+8,a.y+12,{steps:12})
  await page.mouse.up()
  await expect(tabs.getByRole('tab')).toHaveText(['需求详情',second,first])
  await expect(tab('需求详情')).toHaveAttribute('aria-selected','true')
  await tabs.evaluate(el=>Promise.all(el.getAnimations({subtree:true}).map(a=>a.finished.catch(()=>{}))))
  await tab(second).click(right)
  await choose(page,'关闭其他标签页')
  await expect(tabs.getByRole('tab')).toHaveText(['需求详情',second])
  await tab(second).click()
  await button(page,'关闭文件预览').click()
  await expect(page.locator('.worker-files')).toBeVisible()
})

test('需求行右键可独立展开、查看原文及跳转拓扑', async ({page})=>{
  await page.goto(url+'#project/echo')
  const root=page.locator('.need-name').filter({hasText:'语音通话功能接入'})
  await root.click(right)
  await choose(page,'收起子需求')
  await expect(page.locator('.need-card')).toHaveCount(0)
  await root.click(right)
  await choose(page,'查看需求详情')
  const card=page.locator('.need-card')
  await expect(card).toContainText('一对一语音通话')
  await card.locator('h3').click(right)
  await choose(page,'在拓扑中定位')
  await expect(page.locator('.details h3')).toHaveText('接入语音通话')
})
