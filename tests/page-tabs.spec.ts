import { expect,test,type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const strip=(page:Page)=>page.getByRole('tablist',{name:'打开的知识',exact:true})
const tabs=(page:Page)=>strip(page).getByRole('tab')

async function open(page:Page,count:number) {
  await page.goto(base+'#knowledge')
  const rows=page.locator('.memory-list .mod-row')
  for(let i=0;i<count;i++)await rows.nth(i).click()
  await expect(tabs(page)).toHaveCount(count)
  return tabs(page).allTextContents()
}

test('拖动标签时相邻页让位，松手重排不误切页面，Esc 撤销拖动',async({page})=>{
  const [a,b,c]=await open(page,3)
  const items=tabs(page)
  const selected=strip(page).getByRole('tab',{selected:true})
  const first=(await items.nth(0).boundingBox())!
  const last=(await items.nth(2).boundingBox())!
  const drag=async()=>{
    await page.mouse.move(first.x+25,first.y+12)
    await page.mouse.down()
    await page.mouse.move(last.x+25,last.y+12,{steps:12})
    await expect(strip(page).locator('[data-moving=true]')).toHaveCount(1)
    await expect.poll(()=>items.nth(1).evaluate(el=>el.parentElement!.style.transform)).toContain('translateX(-')
  }
  await drag()
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await expect(items).toHaveText([a,b,c])
  await expect(selected).toHaveText(c)
  await expect(strip(page).locator('[data-moving=true]')).toHaveCount(0)
  await expect.poll(()=>strip(page).evaluate(el=>el.getAnimations({subtree:true}).length)).toBe(0)
  await drag()
  await page.mouse.up()
  await expect(items).toHaveText([b,c,a])
  await expect(selected).toHaveText(c)
  await expect(page.locator('.memory-sheet h2')).toHaveText(c)
})

test('键盘切换和移动，右键按范围关闭，中键关闭指定页',async({page})=>{
  const [a,b,c,d]=await open(page,4)
  const items=tabs(page)
  await items.last().press('Home')
  await expect(items.first()).toHaveAttribute('aria-selected','true')
  await items.first().press('Shift+ArrowRight')
  await expect(items).toHaveText([b,a,c,d])
  await expect(items.nth(1)).toBeFocused()
  await expect.poll(()=>strip(page).evaluate(el=>el.getAnimations({subtree:true}).length)).toBe(0)
  await items.nth(1).click({button:'right'})
  await page.getByRole('menuitem',{name:'关闭右侧标签页',exact:true}).click()
  await expect(items).toHaveText([b,a])
  await items.first().click({button:'middle'})
  await expect(strip(page)).toHaveCount(0)
  await expect(page.locator('.memory-sheet h2')).toHaveText(a)
})

test('窄屏溢出标签可从列表选取，减少动态效果时仍可拖拽并滚动到边缘',async({page})=>{
  await page.emulateMedia({reducedMotion:'reduce'})
  const names=await open(page,7)
  await page.setViewportSize({width:390,height:844})
  const holder=strip(page).locator('.page-tab-strip')
  const items=tabs(page)
  await expect(items.last()).toBeInViewport({ratio:.98})
  await strip(page).getByRole('button',{name:'打开的知识列表'}).click()
  await page.getByRole('menuitemradio',{name:names[0],exact:true}).click()
  await expect(items.first()).toBeInViewport({ratio:.98})
  const box=(await holder.boundingBox())!
  await page.mouse.move(box.x+16,box.y+14)
  await page.mouse.down()
  await page.mouse.move(box.x+box.width-1,box.y+14,{steps:8})
  await expect.poll(()=>holder.evaluate(el=>el.scrollLeft)).toBeGreaterThan(180)
  await page.mouse.up()
  await expect(items.first()).toHaveText(names[1])
  await expect(strip(page).getByRole('tab',{selected:true})).toHaveText(names[0])
  expect(await holder.evaluate(el=>el.getAnimations({subtree:true}).length)).toBe(0)
  expect(await strip(page).evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true)
})
