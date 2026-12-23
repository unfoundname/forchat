import { expect, test, type Page } from 'playwright/test'
import { hostFixture } from './helpers/hostFixture'

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const thread=(page:Page)=>page.locator('.thread:visible')
const demo=/回声通讯|离线协作资料整理|雾港来信|语音通话功能接入/
const label=(page:Page,name:string)=>page.getByRole('textbox',{name,exact:true})

test('首屏工作流目录未到达时不能提前新建未绑定的项目会话',async({page})=>{
  let release!:()=>void
  const held=new Promise<void>(resolve=>{release=resolve})
  const h=await hostFixture(page,{api:async r=>{if(r.path==='/workflow-templates')await held;return undefined}})
  try {
    await h.goto()
    await expect(button(page,'新建项目')).toBeDisabled({timeout:1200})
  } finally {release()}
  await expect(button(page,'新建项目')).toBeEnabled()
})

test('同源 /ui/ 从相对构建加载，项目深链读取真实目录及会话，不混用两份消息',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha')
  await expect(thread(page)).toContainText('已收到星港首页的要求。')
  await expect(thread(page)).not.toContainText('星港通知只展示一次。')
  await expect(page.locator('.session-head h1:visible')).toHaveText('首页调整')
  await expect(page.locator('body')).not.toContainText(demo)
  const reads=h.requests.map(r=>r.path)
  for(const path of ['/workspace','/projects','/workflow-templates','/sessions/session-a/messages'])expect(reads).toContain(path)
  expect(reads).not.toContain('/sessions/session-c/messages')
  await button(page,'通知修订').click()
  await expect(thread(page)).toContainText('星港通知只展示一次。')
  await expect(thread(page)).not.toContainText('星港首页的标题要清楚。')
  await button(page,'首页调整').click()
  await expect(thread(page)).toContainText('星港首页的标题要清楚。')
  expect(h.requests.some(r=>r.path==='/sessions/session-b/messages')).toBe(true)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})


test('侧栏改名、置顶与归档取自服务端，重开后能从设置恢复原会话',async({page})=>{
  let name='星港项目',archived=false,pinned=false
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace'){
      const snapshot=h.workspace()
      const project=snapshot.projects.find(p=>p.id==='alpha')!
      project.name=name
      project.pinned=pinned
      project.sessions.find(s=>s.id==='session-b')!.archived=archived
      return {json:{...snapshot,capabilities:{manageNavigation:true}}}
    }
    if(r.path==='/projects/alpha/navigation'){
      if(r.body.action==='rename')name=r.body.name
      else if(r.body.action==='pin')pinned=true
      return {json:{id:'alpha',name,pinned}}
    }
    if(r.path==='/sessions/session-b/navigation'){
      archived=r.body.action==='archive'
      return {json:{saved:true}}
    }
  }})
  await h.goto('?project=alpha')
  const action=async(subject:string,menu:string)=>{
    await button(page,subject).first().click({button:'right'})
    await page.getByText(menu,{exact:true}).first().click()
  }
  await action(name,'本地项目设置')
  await expect(page.getByRole('dialog',{name:'本地项目设置'})).toContainText(h.folders.get('alpha')!)
  await page.getByLabel('项目名称',{exact:true}).fill('归属测试项目')
  await button(page,'保存').click()
  await expect(button(page,'归属测试项目').first()).toBeVisible()
  await action(name,'置顶项目')
  await button(page,'置顶').click()
  await expect.poll(()=>pinned).toBe(true)
  await action('通知修订','归档会话')
  await button(page,'归档').click()
  await expect(button(page,'通知修订')).toHaveCount(0)
  await page.reload()
  await button(page,'设置').click()
  await page.locator('.fc-archive summary').click()
  await button(page,'恢复').click()
  await page.getByRole('dialog',{name:'恢复会话'}).getByRole('button',{name:'恢复',exact:true}).click()
  await expect(button(page,'通知修订')).toBeVisible()
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('归属测试项目')
  expect(h.unexpected).toEqual([])
})

test('无 preload 时 /ui/ 服务错误可重试，不能渲染演示项目或误发请求',async({page})=>{
  let unavailable=true
  const h=await hostFixture(page,{electron:false,api:r=>unavailable&&r.path==='/workspace'
    ?{status:503,json:{error:'隔离工作区服务暂不可用'}}:undefined})
  await h.goto('?project=alpha')
  await expect(page.getByRole('alert')).toContainText('隔离工作区服务暂不可用')
  await expect(page.locator('body')).not.toContainText(demo)
  expect(h.requests.some(r=>r.path.endsWith('/messages'))).toBe(false)
  unavailable=false
  await page.getByRole('button',{name:/重试|重新加载/}).first().click()
  await expect(thread(page)).toContainText('已收到星港首页的要求。')
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('目录与会话分两步创建，第二步失败后只重试本次新会话',async({page})=>{
  let fail=true
  const h=await hostFixture(page,{api:r=>{
    if(fail&&r.method==='POST'&&r.path==='/sessions')return {status:503,json:{error:'新会话服务繁忙'}}
  }})
  await h.goto('?project=alpha')
  await button(page,'新建项目').click()
  const dialog=page.getByRole('dialog',{name:'新建项目'})
  await expect(dialog).toBeVisible()
  await expect(label(page,'工作目录')).toHaveValue(h.folder!)
  await expect(label(page,'项目名称')).toHaveValue('新任务')
  await label(page,'项目名称').fill('样式复查')
  await button(page,'从空目录开始').click()
  await button(page,'创建并打开').click()
  await expect(dialog.getByRole('alert')).toContainText('新会话服务繁忙')
  await expect(label(page,'项目名称')).not.toBeEditable()
  fail=false
  await button(page,'重试新建会话').click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('.session-head:visible')).toContainText('样式复查')
  await expect.poll(()=>h.requests.map(r=>r.path)).toContain('/sessions/new-session-1/messages')
  const writes=h.requests.filter(r=>r.method!=='GET')
  expect(writes.map(r=>[r.method,r.path])).toEqual([['POST','/projects'],['POST','/sessions'],['POST','/sessions']])
  expect(writes[0].body).toEqual({source:h.folder,name:'样式复查',mode:'empty'})
  expect(writes[1].body).toMatchObject({project_id:'gamma',project_name:'样式复查'})
  expect(writes[2].body).toEqual(writes[1].body)
  expect(h.unexpected).toEqual([])
})

test('项目深链选中指定会话，取消目录选择不会写入项目',async({page})=>{
  const h=await hostFixture(page,{folder:null})
  await h.goto('?project=alpha&session=session-b')
  await expect(thread(page)).toContainText('星港通知只展示一次。')
  await button(page,'新建项目').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(thread(page)).toContainText('星港通知只展示一次。')
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('切换会话时迟到的旧响应不能替换前台消息',async({page})=>{
  let release!:()=>void
  const paused=new Promise<void>(resolve=>{release=resolve})
  let held=false
  const h=await hostFixture(page,{api:async r=>{
    if(r.method==='GET'&&r.path==='/sessions/session-a/messages'&&!held){
      held=true
      await paused
      return {json:{messages:[{id:'m-000000000009',role:'user',text:'迟到的首页请求',created_at:1797150100}]}}
    }
  }})
  await h.goto('?project=alpha&session=session-a')
  try{
    await expect.poll(()=>held).toBe(true)
    await button(page,'通知修订').click()
    await expect(thread(page)).toContainText('星港通知只展示一次。')
  }finally{release()}
  await expect(thread(page)).not.toContainText('迟到的首页请求')
  await button(page,'首页调整').click()
  await expect(thread(page)).toContainText('星港首页的标题要清楚。')
  await button(page,'通知修订').click()
  await expect.poll(()=>h.requests.filter(r=>r.path==='/sessions/session-b/messages').length).toBeGreaterThan(1)
  await expect(thread(page)).not.toContainText('迟到的首页请求')
  await expect(thread(page)).toContainText('星港通知只展示一次。')
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('同一项目的两个会话独立保留文字与待发附件，不写浏览器存储',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha')
  const input=label(page,'会话输入框')
  await expect(button(page,'仅记录需求')).toHaveCount(0)
  const file='待发排版条件.txt'
  const remove=button(page,'移除 '+file)
  await expect(thread(page)).toContainText('星港首页的标题要清楚。')
  await input.fill('只讨论首页间距')
  await page.getByLabel('选择附件',{exact:true}).setInputFiles({
    name:file,mimeType:'text/plain',buffer:Buffer.from('标题不超过两行'),
  })
  await expect(remove).toBeVisible()
  await button(page,'通知修订').click()
  await expect(thread(page)).toContainText('星港通知只展示一次。')
  await expect(input).toHaveValue('')
  await expect(remove).toHaveCount(0)
  await input.fill('不要漏掉通知的时间')
  await button(page,'首页调整').click()
  await expect(input).toHaveValue('只讨论首页间距')
  await expect(remove).toBeVisible()
  await button(page,'通知修订').click()
  await expect(input).toHaveValue('不要漏掉通知的时间')
  await expect(remove).toHaveCount(0)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(
    /待发排版条件|标题不超过两行|只讨论首页间距|不要漏掉通知的时间|星港通知只展示一次/)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('项目深链不能借用其他项目的会话；已绑定目录仅向 preload 传项目编号',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha&session=session-c')
  await expect(page.getByRole('alert')).toContainText('来源会话不在当前项目')
  await expect(page.locator('main:visible')).not.toContainText('请归档山谷文档。')
  await button(page,'项目操作 · 星港项目').click()
  await page.getByRole('menuitem',{name:'在资源管理器中打开'}).click()
  await expect.poll(()=>h.opened).toEqual(['alpha'])
  expect(h.requests.some(r=>r.path.endsWith('/messages'))).toBe(false)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('为已有项目关联目录不创建另一项目，使用项目编号限定的 source 接口',async({page})=>{
  const h=await hostFixture(page)
  h.folders.delete('alpha')
  await h.goto('?project=alpha&page=project')
  await expect(page.locator('.fc-project')).not.toContainText('关联文件夹')
  await button(page,'项目操作 · 星港项目').click()
  await page.getByRole('menuitem',{name:'关联文件夹'}).click()
  const dialog=page.getByRole('dialog',{name:'关联文件夹'})
  await expect(dialog).toBeVisible()
  await expect(label(page,'项目名称')).toHaveValue('星港项目')
  await expect(label(page,'项目名称')).not.toBeEditable()
  await expect(label(page,'工作目录')).toHaveValue(h.folder!)
  await button(page,'关联文件夹').click()
  await expect(dialog).toHaveCount(0)
  await button(page,'项目操作 · 星港项目').click()
  await expect(page.getByRole('menuitem',{name:'在资源管理器中打开'})).toBeVisible()
  expect(h.requests.filter(r=>r.method!=='GET').map(({method,path,body})=>({method,path,body})))
    .toEqual([{method:'POST',path:'/projects/alpha/source',body:{source:h.folder}}])
  expect(h.unexpected).toEqual([])
})
