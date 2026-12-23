import { test,expect,type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const menu=(p:Page)=>p.getByRole('menu',{name:'右键菜单',exact:true})
const item=(p:Page,name:string)=>menu(p).getByRole('menuitem',{name,exact:true})
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const input=(p:Page)=>p.getByRole('textbox',{name:'会话输入框',exact:true})

test.beforeEach(async ({page})=>{
  // Exercise the real editor without reading or modifying the system clipboard.
  await page.addInitScript(()=>{
    let value='测试输入'
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
      writeText:async(text:string)=>{value=text},
      readText:async()=>value,
    }})
  })
})

test('普通空白、搜索入口和弹窗搜索框均禁用系统菜单',async({page})=>{
  await page.goto(base)
  await button(page,'搜索').waitFor()
  const suppressed=async(selector:string)=>page.locator(selector).first().evaluate(el=>{
    const e=new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:140,clientY:130,button:2})
    el.dispatchEvent(e)
    return e.defaultPrevented
  })
  expect(await suppressed('body')).toBe(true)
  expect(await suppressed('[aria-label="搜索"]')).toBe(true)
  await expect(menu(page)).toHaveCount(0)
  await button(page,'搜索').click()
  const search=page.getByRole('textbox',{name:'搜索内容'})
  await search.fill('需求')
  await search.click({button:'right'})
  expect(await suppressed('.search-dialog input')).toBe(true)
  await expect(menu(page)).toHaveCount(0)
  await expect(page.getByRole('dialog')).toBeVisible()
})

test('按键打开编辑菜单，剪切粘贴更新受控草稿，关闭后焦点回到编辑器',async({page})=>{
  await page.goto(base+'#session/voice')
  const editor=input(page)
  await editor.fill('需求草稿')
  await editor.selectText()
  await editor.press('Shift+F10')
  await expect(item(page,'剪切')).toBeFocused()
  await page.keyboard.press('End')
  await expect(item(page,'全选')).toBeFocused()
  await page.keyboard.press('Home')
  await page.keyboard.press('Enter')
  await expect(editor).toHaveValue('')
  await editor.click({button:'right'})
  await expect(item(page,'复制')).toBeDisabled()
  await item(page,'粘贴').click()
  await expect(editor).toHaveValue('需求草稿')
  await page.reload()
  await expect(editor).toHaveValue('需求草稿')
  await editor.press('Shift+F10')
  await expect(menu(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)
  await expect(editor).toBeFocused()
})

test('界面边缘的业务菜单可避让，滚动、外部点击和切换菜单均正确关闭',async({page})=>{
  await page.goto(base)
  await page.setViewportSize({width:390,height:720})
  const row=page.locator('.run-line .run-button').first()
  await row.evaluate(el=>el.dispatchEvent(new MouseEvent('contextmenu',{button:2,clientX:388,clientY:718,cancelable:true,bubbles:true})))
  await expect(item(page,'打开会话')).toBeVisible()
  await expect.poll(async()=>{
    const rect=await menu(page).boundingBox()
    return !!rect&&rect.x>=0&&rect.y>=0&&rect.x+rect.width<=390&&rect.y+rect.height<=720
  }).toBe(true)
  await page.locator('.run-items').first().dispatchEvent('scroll')
  await expect(menu(page)).toHaveCount(0)
  await row.click({button:'right'})
  await expect(menu(page)).toHaveCount(1)
  await page.mouse.click(20,80)
  await expect(menu(page)).toHaveCount(0)
  await row.focus()
  await page.keyboard.press('Shift+F10')
  await item(page,'打开会话').click()
  await expect(page).toHaveURL(/#session\//)
  await expect(menu(page)).toHaveCount(0)
})

test('对话框编辑菜单处于顶层，Escape 只退出当前菜单',async({page})=>{
  await page.goto(base+'#workflows/fullstack')
  await button(page,'管理工作流').click()
  await page.getByRole('menuitem',{name:'编辑工作流'}).click()
  const dialog=page.getByRole('dialog',{name:'编辑工作流'})
  const title=dialog.getByRole('textbox',{name:'名称'})
  await title.click({button:'right'})
  await expect(dialog.getByRole('menu')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await expect(menu(page)).toHaveCount(0)
  await expect(title).toBeFocused()
  await title.click({button:'right'})
  await item(page,'全选').click()
  await title.press('Shift+F10')
  await item(page,'复制').click()
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe('全栈开发')
  await expect(dialog).toBeVisible()
})
