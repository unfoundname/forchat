import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base = process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const brief = `按需求拆分语音通话
1. 通话面板
   - 静音与挂断
   - 切换音频设备
2. 通话记录
   - 保存时长
   - 未接来电提醒`

for (const count of [8,9]) test(count+' 个动态实例按真实父子关系排列，两种视角保留重复角色编号和独立验收', async ({page}) => {
  const click = (name:string) => page.getByRole('button',{ name,exact:true }).click()
  await page.setViewportSize({width:1366,height:820})
  await page.goto(base+'#project/echo')
  await click('新建项目会话')
  await page.getByRole('textbox',{name:'会话输入框'}).fill(count===8 ? brief : brief+'\n   - 显示通话时间')
  await click('发送需求')
  await page.locator('.turn').getByRole('button',{name:'查看拓扑'}).click()
  const canvas = page.locator('.graph-view')
  const nodes = canvas.locator('.vertex')
  await expect(nodes).toHaveCount(count)
  const roles = await canvas.locator('.branch-caption b').allTextContents()
  expect(new Set(roles).size).toBe(count)
  expect(roles).toContain('独立验收')
  const parent = nodes.filter({hasText:'通话记录'})
  const child = nodes.filter({hasText:'保存时长'})
  expect(await child.getAttribute('data-parent')).toBe(await parent.getAttribute('data-instance'))
  await click('需求视角')
  await expect(child.locator('b')).toHaveText('保存时长')
  await expect(child.locator('small')).toHaveText(/需求开发 \d+/)
  for (const [width,height] of [[1366,820],[390,844],[320,640]]) {
    await page.setViewportSize({width,height})
    if (width===320) await click('适应画布')
    await expect.poll(() => canvas.evaluate((el,n)=>{
      const view = el.getBoundingClientRect()
      const entries = [...el.querySelectorAll('.branch-entry')].map(node=>node.getBoundingClientRect())
      return entries.length===n && entries.every((a,i) =>
        a.left>=view.left-1 && a.right<=view.right+1 && a.top>=view.top-1 && a.bottom<=view.bottom+1 &&
        entries.slice(i+1).every(b=>a.left>=b.right-1 || b.left>=a.right-1 || a.top>=b.bottom-1 || b.top>=a.bottom-1))
    },count)).toBe(true)
  }
})
