import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const field=(p:Page,name='会话输入框')=>p.getByRole('textbox',{name,exact:true})
const unsaved=(p:Page)=>p.getByRole('region',{name:'未保存的修改'})
const conflict=(p:Page)=>p.getByRole('region',{name:'跨窗口编辑'})
const key='workbench.v1.'
const session='#session/voice'
const file='排查记录.txt'
const bytes='CONTENT_NEVER_STORED_IN_WEB_STORAGE'
const attach=async(p:Page)=>{
  await p.getByLabel('选择附件',{exact:true}).setInputFiles({name:file,mimeType:'text/plain',buffer:Buffer.from(bytes)})
  await expect(button(p,'移除 '+file)).toBeVisible()
}
const get=(p:Page,name:string)=>p.evaluate(k=>localStorage.getItem(k),key+name)
const local=(p:Page)=>p.evaluate(()=>({
  draft:JSON.parse(localStorage.getItem('workbench.v1.draft.voice')??'{}').text,
  files:JSON.parse(localStorage.getItem('workbench.v1.attachments.voice')??'[]').map((f:{name:string})=>f.name),
}))
type Fault='all'|'denied'|'draft'|'clear'|'none'
async function fail(p:Page,mode:Fault){
  await p.evaluate(mode=>{
    const source=window as Window&{save?:typeof Storage.prototype.setItem;writes?:string[]}
    const save=source.save??=Storage.prototype.setItem
    source.writes=[]
    Storage.prototype.setItem=function(k,v){
      if(k.startsWith('workbench.v1.')){
        if(mode==='denied')throw new DOMException('read only','SecurityError')
        if(this===localStorage){
          if(mode==='all'||(k==='workbench.v1.draft.voice'&&
            (mode==='draft'||mode==='clear'&&JSON.parse(v).text==='')))throw new DOMException('quota','QuotaExceededError')
          source.writes!.push(k)
        }
      }
      return save.call(this,k,v)
    }
  },mode)
}

test('配额耗尽时文字和附件可在本窗口刷新恢复，重试只写一次，不代替用户发送',async({page})=>{
  await page.goto(base+session)
  await expect(field(page)).toBeVisible()
  await fail(page,'all')
  const before=await get(page,'feedback')
  await field(page).fill('核对附件中的排查步骤')
  await attach(page)
  await expect(unsaved(page)).toContainText('会话草稿未保存')
  await button(page,'发送需求').click()
  await expect(unsaved(page)).toContainText('存储空间不足')
  await expect(unsaved(page)).toContainText('刷新后可恢复')
  expect(await get(page,'feedback')).toBe(before)
  expect(await local(page)).toEqual({draft:'',files:[]})
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(bytes)
  await page.reload()
  await expect(field(page)).toHaveValue('核对附件中的排查步骤')
  await expect(button(page,'移除 '+file)).toBeVisible()
  await expect(unsaved(page)).toBeVisible()
  await fail(page,'none')
  await button(page,'重试保存').click()
  await expect(unsaved(page)).toHaveCount(0)
  expect(await local(page)).toEqual({draft:'核对附件中的排查步骤',files:[file]})
  const writes=await page.evaluate(()=>(window as Window&{writes:string[]}).writes.filter(k=>/\.(draft|attachments)\./.test(k)))
  expect(writes.sort()).toEqual([key+'attachments.voice',key+'draft.voice'])
  expect(await get(page,'feedback')).toBe(before)
  await page.reload()
  await button(page,'预览 '+file).click()
  await expect(page.locator('.file-plain')).toContainText(bytes)
  await button(page,'发送需求').click()
  await expect(field(page)).toHaveValue('')
  await expect(page.locator('.turn')).toHaveCount(1)
})

test('未写入的本窗口文字和附件不被另一窗口冲掉，恢复空间后先备份再手动合并',async({page,context})=>{
  const other=await context.newPage()
  await Promise.all([page,other].map(p=>p.goto(base+session)))
  await expect(field(page)).toBeVisible()
  await expect(field(other)).toBeVisible()
  await fail(page,'all')
  await field(page).fill('甲窗口待保存')
  await attach(page)
  await field(other).fill('乙窗口另有补充')
  await button(page,'比较版本').click()
  await expect(conflict(page).locator('.copy-content')).toContainText([/甲窗口待保存.*排查记录.txt/s,'乙窗口另有补充'])
  await expect(field(page)).toHaveValue('甲窗口待保存')
  await expect(button(page,'移除 '+file)).toBeVisible()
  await page.reload()
  await expect(field(page)).toHaveValue('甲窗口待保存')
  await button(page,'比较版本').click()
  await button(page,'重试备份').click()
  await expect(conflict(page)).toContainText('两份修改都已保留')
  await fail(page,'draft')
  await button(page,'保留本窗口').click()
  await expect(conflict(page)).toContainText('共享版本未更新')
  expect(await local(other)).toEqual({draft:'乙窗口另有补充',files:[]})
  expect(await get(other,'feedback')).toBeNull()
  await fail(page,'none')
  await button(page,'保留本窗口').click()
  await expect(conflict(page)).toHaveCount(0)
  await expect(field(other)).toHaveValue('乙窗口另有补充')
  await button(other,'比较版本').click()
  await button(other,'采用其他窗口').click()
  await expect(field(other)).toHaveValue('甲窗口待保存')
  await button(other,'预览 '+file).click()
  await expect(other.locator('.file-plain')).toContainText(bytes)
})

test('只读且没有临时存储时清楚告知刷新风险，保持编辑并允许重试',async({page})=>{
  await page.setViewportSize({width:390,height:720})
  await page.goto(base+'#project/harbor?section=desk')
  const note=field(page,'项目随手记')
  await expect(note).toBeVisible()
  await fail(page,'denied')
  await note.fill('保留窗外的雨声')
  await button(page,'详情').click()
  await expect(unsaved(page)).toContainText('无法写入本机存储')
  await expect(unsaved(page)).toContainText('关闭或刷新前请复制')
  await expect(button(page,'复制内容')).toBeInViewport()
  await button(page,'重试保存').click()
  await expect(unsaved(page)).toBeVisible()
  await button(page,'收起保存详情').click()
  await note.fill('保留窗外的雨声与回声')
  await fail(page,'none')
  await button(page,'重试保存').click()
  await expect(unsaved(page)).toHaveCount(0)
  await page.reload()
  await expect(note).toHaveValue('保留窗外的雨声与回声')
})

test('发送已经成功但草稿清理失败，刷新和重试均不重复发送',async({page})=>{
  await page.goto(base+session)
  await field(page).fill('你好')
  await fail(page,'clear')
  await button(page,'发送需求').click()
  await expect(page.locator('.turn')).toHaveCount(1)
  await expect(unsaved(page)).toContainText('会话草稿未清理')
  await page.reload()
  await expect(field(page)).toHaveValue('')
  await expect(button(page,'发送需求')).toBeDisabled()
  await button(page,'重试保存').click()
  await expect(unsaved(page)).toHaveCount(0)
  await expect(page.locator('.turn')).toHaveCount(1)
  expect(await local(page)).toEqual({draft:'',files:[]})
})

test('另一窗口的变更尚未通知时，重试先检查本机最新版本',async({page,context})=>{
  const other=await context.newPage()
  await page.addInitScript(()=>window.addEventListener('storage',e=>e.stopImmediatePropagation(),true))
  await Promise.all([page,other].map(p=>p.goto(base+session)))
  await expect(field(page)).toBeVisible()
  await expect(field(other)).toBeVisible()
  await fail(page,'all')
  await field(page).fill('尚未保存的新意见')
  await field(other).fill('另一窗口已保存的意见')
  await expect(unsaved(page)).toBeVisible()
  await fail(page,'none')
  await button(page,'重试保存').click()
  await expect(conflict(page).locator('.copy-content')).toHaveText(['尚未保存的新意见','另一窗口已保存的意见'])
  expect((await local(other)).draft).toBe('另一窗口已保存的意见')
  await button(page,'采用其他窗口').click()
  await expect(field(page)).toHaveValue('另一窗口已保存的意见')
  await page.reload()
  await expect(field(page)).toHaveValue('另一窗口已保存的意见')
  await expect(unsaved(page)).toHaveCount(0)
})

test('旧窗口的副本在只读时仍可比较，恢复权限后再取回',async({page,context})=>{
  const other=await context.newPage()
  await Promise.all([page,other].map(p=>p.goto(base+session)))
  await expect(field(other)).toBeVisible()
  await field(page).fill('旧窗口的本地意见')
  await expect(field(other)).toHaveValue('旧窗口的本地意见')
  await field(other).fill('目前共享的意见')
  await expect(conflict(page)).toBeVisible()
  await page.close()
  await button(other,'查看上次版本').click()
  await fail(other,'denied')
  await button(other,'恢复到本窗口').click()
  await expect(conflict(other)).toContainText('上次版本仍保留')
  await expect(field(other)).toHaveValue('目前共享的意见')
  await fail(other,'none')
  await button(other,'恢复到本窗口').click()
  await expect(field(other)).toHaveValue('旧窗口的本地意见')
  expect((await local(other)).draft).toBe('目前共享的意见')
  await button(other,'保留本窗口').click()
  await expect(conflict(other)).toHaveCount(0)
  expect((await local(other)).draft).toBe('旧窗口的本地意见')
})
