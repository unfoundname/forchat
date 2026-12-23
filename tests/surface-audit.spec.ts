import {test,expect} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const views=[
  ['','.run-toolbar'],['#session/voice','.browser-tools'],['#project/echo','.need-columns'],
  ['#project/echo?section=files','.project-file-controls'],['#project/echo?section=git','.git-toolbar'],
  ['#workflows/requirement-driven','.dc-view'],['#workflows/fullstack/workers/frontend','.worker-edit'],
  ['#workflows/fullstack/compare/diff','.version-diff'],['#workflows/fullstack/compare/flow','.cmp-rail'],
  ['#knowledge/appearance','.memory-sheet'],['#plugins','.ext-plugin'],['#plugins/rules','.ext-rule'],
] as const

for(const [width,height,dark] of [[1440,900,false],[390,844,true]] as const) {
  test('主要工作面全局右键保护、菜单边界和主题 '+width,async({page})=>{
    test.setTimeout(60000)
    const errors:string[]=[]
    page.on('pageerror',error=>errors.push(error.message))
    await page.setViewportSize({width,height})
    await page.addInitScript(dark=>localStorage.setItem('workbench.v1.appearance',JSON.stringify({
      theme:dark?'dark':'light',density:dark?'compact':'standard',
    })),dark)
    for(const [hash,selector] of views) {
      await page.goto(base+hash)
      await page.locator(selector).first().waitFor()
      await expect(page.locator('html')).toHaveAttribute('data-theme',dark?'dark':'light')
      for(const area of ['.caption','.workspace',selector]) {
        const prevented=await page.locator(area).first().evaluate(node=>{
          const event=new MouseEvent('contextmenu',{button:2,bubbles:true,cancelable:true,
            clientX:innerWidth-1,clientY:innerHeight-1})
          node.dispatchEvent(event)
          return event.defaultPrevented
        })
        expect(prevented,hash+' '+area).toBe(true)
        const menu=page.locator('.context-menu:visible')
        if(await menu.count()) {
          const rect=await menu.boundingBox()
          expect(rect!.x).toBeGreaterThanOrEqual(0)
          expect(rect!.y).toBeGreaterThanOrEqual(0)
          expect(rect!.x+rect!.width).toBeLessThanOrEqual(width+1)
          expect(rect!.y+rect!.height).toBeLessThanOrEqual(height+1)
          await page.keyboard.press('Escape')
        }
      }
      expect(await page.locator('.desktop-body').evaluate(el=>el.scrollWidth-el.clientWidth),hash).toBeLessThanOrEqual(1)
    }
    expect(errors).toEqual([])
  })
}
