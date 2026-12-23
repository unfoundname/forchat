import { test,expect,type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=(process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href)+'#session/voice'
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})

test('分栏只接受主键拖动，松手保存，Esc 取消，双击还原',async({page})=>{
  await page.goto(base)
  const grip=page.getByRole('separator')
  const saved=()=>page.evaluate(()=>localStorage.getItem('workbench.v1.preview-width'))
  await expect(grip).toHaveAttribute('aria-valuenow','49')
  const box=(await grip.boundingBox())!
  const grab=async(button:'left'|'right')=>{
    await page.mouse.move(box.x+4,box.y+180)
    await page.mouse.down({button})
    await page.mouse.move(box.x+135,box.y+180,{steps:6})
  }
  await grab('right')
  await page.mouse.up({button:'right'})
  await expect(grip).toHaveAttribute('aria-valuenow','49')
  await page.keyboard.press('Escape')
  await grab('left')
  await expect(grip).not.toHaveAttribute('aria-valuenow','49')
  expect(await saved()).toBe('49')
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await expect(grip).toHaveAttribute('aria-valuenow','49')
  await grab('left')
  await page.mouse.up()
  await expect.poll(saved).not.toBe('49')
  await page.reload()
  await expect(grip).not.toHaveAttribute('aria-valuenow','49')
  await grip.dblclick()
  await expect.poll(saved).toBe('49')
  await page.emulateMedia({reducedMotion:'reduce'})
  await expect(page.locator('.companion')).toHaveCSS('transition-duration','0s')
})

test('地址栏右键编辑保留尚未提交的地址和选区',async({page})=>{
  await page.goto(base)
  const address=page.getByLabel('预览地址',{exact:true})
  await address.fill('/contact')
  await address.selectText()
  await address.click({button:'right'})
  await expect(address).toHaveValue('/contact')
  await page.getByRole('menuitem',{name:'全选',exact:true}).click()
  await expect(address).toBeFocused()
  expect(await address.evaluate((el:HTMLInputElement)=>el.value.slice(el.selectionStart!,el.selectionEnd!))).toBe('/contact')
  await address.press('Enter')
  await expect(page.locator('.preview-contact')).toBeVisible()
})

test('网页附件切换标签保留阅读位置，最大化选取时 Esc 先取消选取',async({page})=>{
  await page.goto(base)
  await page.locator('.compose-box input[type=file]').setInputFiles({
    name:'原型.html',mimeType:'text/html',buffer:Buffer.from('<button>保存</button>'+'<p>列表</p>'.repeat(100)),
  })
  await button(page,'预览 原型.html').click()
  await button(page,'网页预览').click()
  const item=page.frameLocator('iframe[title="静态网页预览"]').locator('button')
  await item.evaluate(el=>el.ownerDocument.scrollingElement!.scrollTop=580)
  const tabs=page.locator('.desk-tabs').getByRole('tab')
  await tabs.first().click()
  await tabs.last().click()
  await expect.poll(()=>item.evaluate(el=>el.ownerDocument.scrollingElement!.scrollTop)).toBe(580)
  await button(page,'放大文件预览').click()
  await button(page,'与 Agent 对话').click()
  await button(page,'选取元素').click()
  await item.hover()
  await expect(page.locator('.file-viewer')).toHaveAttribute('data-picking','true')
  await page.keyboard.press('Escape')
  await expect(page.locator('.file-viewer')).toHaveAttribute('data-picking','false')
  await expect(page.locator('.agent-dock')).toBeVisible()
  await expect(button(page,'还原文件预览')).toBeVisible()
})
