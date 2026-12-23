import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const alpha='project:alpha'
const scopes=[{scope:'personal',name:'个人'},{scope:alpha,name:'星港项目'}]
const id='a'.repeat(32)
const doc={title:'交付记录',text:'把实拍和验包结果分开保存。',id,loading:'startup',updatedAt:1797150100}
test('从项目进入知识库保持当前范围，用现有 Markdown 阅读器查看导入资料',async({page})=>{
  const text='## 验收入口\n\n**独验**还要核对发布清单。\n\n![插图](https://example.invalid/picture.png)'
  const h=await hostFixture(page,{api:({path})=>{
    if(path==='/memory')return {json:{scopes,enabled:true}}
    if(decodeURIComponent(path)==='/memory/'+alpha)return {json:{entries:[{...doc,text}],hasMore:false}}
    if(path==='/memory/personal')return {json:{entries:[],hasMore:false}}
  }})
  const outside:string[]=[]
  page.on('request',r=>{if(r.url().includes('example.invalid'))outside.push(r.url())})
  await h.goto('?project=alpha&page=project')
  await button(page,'知识库').click()
  await expect(button(page,'记忆范围')).toContainText('星港项目')
  await page.getByText(doc.title,{exact:true}).click()
  await expect(page.getByRole('heading',{name:'验收入口'})).toBeVisible()
  await expect(page.locator('.memory-body strong')).toHaveText('独验')
  expect(h.requests.some(r=>r.path==='/memory/personal')).toBe(false)
  expect(outside).toEqual([])
  await button(page,'记忆范围').click()
  await page.getByRole('menuitemradio',{name:'个人',exact:true}).click()
  await expect(page).not.toHaveURL(/project=alpha/)
  await expect(button(page,'记忆范围')).toContainText('个人')
})
test('项目知识从文件导入，编辑与删除按服务器版本校验，能查看加载方式并暂停加载',async({page})=>{
  let enabled=true
  let entries:typeof doc[]=[]
  const h=await hostFixture(page,{api:({path,method,body})=>{
    if(path==='/memory'){
      if(method==='POST')enabled=body.enabled
      return {json:{scopes,enabled}}
    }
    const route=decodeURIComponent(path)
    if(route==='/memory/'+alpha+'/forget'){
      if(body.id!==id||body.expectedUpdatedAt!==1797150101)return {status:409}
      entries=[]
      return {json:{forgotten:true}}
    }
    if(route==='/memory/'+alpha){
      if(method==='POST'){
        if(entries.length&&body.expectedUpdatedAt!==doc.updatedAt)return {status:409}
        entries=[{...body,id,updatedAt:doc.updatedAt+entries.length}]
        return {json:entries[0]}
      }
      return {json:{entries,hasMore:false,startup:{ids:entries.filter(e=>e.loading==='startup').map(e=>e.id),deferred:0}}}
    }
  }})
  await h.goto('?page=knowledge&project=alpha')
  await expect(button(page,'新建知识')).toBeVisible()
  const chooser=page.waitForEvent('filechooser')
  await button(page,'导入知识文件').click()
  await (await chooser).setFiles({name:'交付记录.md',mimeType:'text/markdown',buffer:Buffer.from(doc.text)})
  const dialog=page.getByRole('dialog')
  await expect(dialog.getByLabel('标题',{exact:true})).toHaveValue(doc.title)
  await dialog.getByLabel('加载方式',{exact:true}).selectOption('startup')
  await button(page,'保存').click()
  const detail=page.getByRole('region',{name:'知识详情'})
  await expect(detail).toContainText(doc.text)
  await expect(detail).toContainText('启动加载')
  await button(page,'编辑知识').click()
  await dialog.getByLabel('标题',{exact:true}).fill('交付约定')
  await dialog.getByLabel('加载方式',{exact:true}).selectOption('on_demand')
  await button(page,'保存').click()
  await expect(detail).toContainText('交付约定')
  await expect(detail).toContainText('按需读取')
  await button(page,'删除知识').click()
  await button(page,'确认删除').click()
  await expect(detail).toHaveCount(0)
  await expect(page.getByText('此范围还没有保存的记忆')).toBeVisible()
  await page.setViewportSize({width:360,height:760})
  await button(page,'如何加载').click()
  await expect(dialog).toContainText('星港项目')
  await dialog.getByRole('switch',{name:'启用知识库'}).click()
  await expect(dialog.getByRole('switch')).not.toBeChecked()
  await page.keyboard.press('Escape')
  await expect(button(page,'如何加载')).toBeInViewport()
  await expect(button(page,'新建知识')).toBeInViewport()
  expect(h.requests.filter(r=>r.method==='POST'&&r.path.startsWith('/memory')).map(r=>r.body)).toEqual([
    {title:doc.title,text:doc.text,loading:'startup'},
    {title:'交付约定',text:doc.text,loading:'on_demand',id,expectedUpdatedAt:doc.updatedAt},
    {id,expectedUpdatedAt:doc.updatedAt+1},{enabled:false},
  ])
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(doc.text)
})

test('知识更新冲突时保留输入并对照新版，拒绝剪裁过长的导入文件',async({page})=>{
  let changed=false
  const latest={...doc,text:'另一窗口的新要求',updatedAt:doc.updatedAt+1}
  const h=await hostFixture(page,{api:({path,method})=>{
    if(path==='/memory')return {json:{scopes,enabled:true}}
    if(path==='/memory/personal'){
      if(method==='POST'){
        changed=true
        return {status:409,json:{error:'已在另一窗口修改，请核对最新内容。'}}
      }
      return {json:{entries:[changed?latest:doc],hasMore:false}}
    }
  }})
  await h.goto('?page=knowledge')
  await page.getByText(doc.title,{exact:true}).click()
  await button(page,'编辑知识').click()
  const dialog=page.getByRole('dialog')
  const field=dialog.getByLabel('正文',{exact:true})
  await field.fill('保留输入内容')
  await button(page,'保存').click()
  await expect(dialog.getByRole('alert')).toContainText('另一窗口')
  await expect(field).toHaveValue('保留输入内容')
  await expect(dialog).toContainText(latest.text)
  await expect(button(page,'保存')).toBeDisabled()
  await button(page,'以新版为基础继续编辑').click()
  await expect(field).toHaveValue('保留输入内容')
  await expect(button(page,'保存')).toBeEnabled()
  await button(page,'取消').click()
  await expect(page.getByRole('region',{name:'知识详情'})).toContainText(latest.text)
  const chooser=page.waitForEvent('filechooser')
  await button(page,'导入知识文件').click()
  await (await chooser).setFiles({name:'超长.txt',mimeType:'text/plain',buffer:Buffer.from('大'.repeat(8001))})
  await expect(page.getByRole('alert')).toContainText('8000')
  expect(h.requests.filter(r=>r.method==='POST'&&r.path.startsWith('/memory')).length).toBe(1)
})
