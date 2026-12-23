import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const html='<!doctype html><section id="order"><button class="buy" disabled>已售罄</button>'+
  '<input type="password" value="hidden-sample"><textarea>never-transmit</textarea><p>零件清单</p></section>'+
  '<div style="--brand:#087e72;background:var(--brand)"><svg width="50" height="20" viewBox="0 0 50 20" onload="alert(1)">'+
  '<path d="M0 12L20 4" fill="url(#plot)" stroke="url(https://example.invalid/x)"/>'+
  '<foreignObject><a href="/bad">跳转</a></foreignObject><image href="/leak"/><animate/><script>alert(1)</script></svg></div>'

async function preview(page:Page){
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/projects/alpha/repository')return {json:{entries:[{kind:'file',name:'订单.html',size:html.length}]}}
    if(r.path==='/projects/alpha/repository-file')return {headers:{'content-type':'text/html'},body:html}
  }})
  await h.goto('?project=alpha&page=overview')
  await page.locator('.fc-project').getByRole('button',{name:'项目文件',exact:true}).click()
  await button(page,'订单.html').click()
  await button(page,'网页预览').click()
  const frame=page.frameLocator('iframe[title="静态网页预览"]')
  await expect(frame.locator('[type=password]')).toHaveValue('')
  await button(page,'选取元素').click()
  return {frame,h}
}

test('工作树静态回看保留基础图表和主题色，丢弃可执行和外联元素',async({page})=>{
  const {frame}=await preview(page)
  const plot=frame.locator('svg')
  await expect(plot).toHaveAttribute('viewBox','0 0 50 20')
  await expect(plot.locator('path')).toHaveAttribute('fill','url(#plot)')
  await expect(frame.locator('div:has(svg)')).toHaveCSS('background-color','rgb(8, 126, 114)')
  await expect(frame.locator('svg [stroke],svg[onload],svg [href],svg script,svg animate,svg foreignObject')).toHaveCount(0)
})

test('从项目概览引用禁用按钮时可以选择会话，其他会话不受影响',async({page})=>{
  const {frame,h}=await preview(page)
  const target=frame.locator('button')
  const bounds=await target.boundingBox()
  if(!bounds)throw Error('fixture button unavailable')
  await page.mouse.click(bounds.x+12,bounds.y+8)
  const prompt=page.getByRole('dialog',{name:'引用到会话'})
  await prompt.getByRole('button',{name:'通知修订'}).click()
  await expect(button(page,'查看元素引用')).toContainText('已售罄')
  await page.locator('.sidebar').getByRole('button',{name:'首页调整',exact:true}).click()
  await expect(button(page,'查看元素引用')).toHaveCount(0)
  await page.locator('.sidebar').getByRole('button',{name:'通知修订',exact:true}).click()
  await expect(button(page,'查看元素引用')).toContainText('已售罄')
  expect(h.unexpected).toEqual([])
})

test('选中容器后可以新建会话并引用，表单内容不会跟随',async({page})=>{
  const {frame,h}=await preview(page)
  await frame.getByText('零件清单').hover()
  await frame.locator('body').press('ArrowUp')
  await frame.locator('body').press('Enter')
  await button(page,'新建会话并引用').click()
  await button(page,'查看元素引用').click()
  const dialog=page.getByRole('dialog',{name:'网页元素引用'})
  await expect(dialog).toContainText('section#order')
  await expect(dialog).not.toContainText(/hidden-sample|never-transmit/)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('textbox',{name:'会话输入框'})).toHaveValue('')
  expect(h.unexpected).toEqual([])
})
