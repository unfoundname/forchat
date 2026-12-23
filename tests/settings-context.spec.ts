import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href

test('设置右键可以单独恢复选项或一组偏好，不影响其它组',async({page})=>{
  await page.goto(base+'#settings')
  const dialog=page.getByRole('dialog')
  const button=(name:string)=>dialog.getByRole('button',{name,exact:true})
  const menu=(name:string)=>dialog.getByRole('menuitem',{name,exact:true})
  await button('深色').click()
  await button('紧凑').click()
  await button('深色').click({button:'right'})
  await menu('恢复此项默认值').click()
  await expect(button('浅色')).toHaveAttribute('aria-pressed','true')
  await expect(button('紧凑')).toHaveAttribute('aria-pressed','true')
  await button('会话').click()
  await button('Ctrl + Enter').click()
  await button('外观').click({button:'right'})
  await menu('恢复本组默认值').click()
  await expect(button('Ctrl + Enter')).toHaveAttribute('aria-pressed','true')
  await button('外观').click()
  await expect(button('标准')).toHaveAttribute('aria-pressed','true')
  for(const width of [320,375,660,1180]) {
    await page.setViewportSize({width,height:730})
    expect(await dialog.evaluate(element=>element.scrollWidth-element.clientWidth)).toBeLessThanOrEqual(1)
  }
})

test('搜索右键无菜单，方向键选择结果，输入时从首项重新开始',async({page})=>{
  await page.goto(base)
  await page.getByRole('button',{name:'搜索',exact:true}).click()
  const input=page.getByRole('textbox',{name:'搜索内容'})
  await input.fill('工作流')
  await input.click({button:'right'})
  await expect(page.getByRole('menu')).toHaveCount(0)
  const results=page.locator('.search-results button')
  await input.press('ArrowDown')
  await expect(results.nth(1)).toHaveAttribute('aria-current','true')
  await input.fill('知识库')
  await expect(results.first()).toHaveAttribute('aria-current','true')
  await input.press('Enter')
  await expect(page).toHaveURL(/#knowledge$/)
})
