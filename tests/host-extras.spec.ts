import {expect,test,type Page} from 'playwright/test'
import {hostFixture,type MockRequest} from './helpers/hostFixture'

const control=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const privateMarker='fixture-private-do-not-render'
const scopes={enabled:true,scopes:[
  {scope:'personal',name:'个人'},{scope:'project:alpha',name:'星港项目'},
]}
const entry=(index:number,title:string)=>({id:index.toString(16).padStart(32,'0'),
  title,text:'只在本窗口阅读的说明 '+index,createdAt:1797150000,updatedAt:1797150100})
const plugin={id:'sample',manifest:{
  manifest_version:'2',id:'sample',name:'星港工作台扩展',version:'3.1.7',api_version:'2',
  runtime:'process',entry:'sample-bin',permissions:['network'],capabilities:['ui','tool'],
  contributes:{pages:[{id:'guide',title:'<b data-fixture-ui>安装说明</b>'}]},metadata:{secret:privateMarker},
},settings:{trusted:true,auto_execute:false,grants:['network'],token:privateMarker}}

function pluginApi({path}:MockRequest) {
  if(path==='/plugins/sample')return {json:plugin}
  if(path==='/triggers/rules')return {json:{rules:[
    {id:'rule-a',name:'整理书签',source:'browser',action:'inbox',workflow:'',time:'09:00',
      instruction:privateMarker,enabled:true,weekdays_only:false,updated_at:1797150000,next_at:null},
  ]}}
  if(path==='/triggers/events')return {json:{events:[
    {id:'event-1',plugin_id:'sample',rule_name:'核对引用',rule_id:'rule-b',run_id:'run-beta',type:'page',
      payload:{note:privateMarker},result:{secret:privateMarker},status:'done',created_at:1797150350},
  ]}}
}

async function readOnly(page:Page,h:Awaited<ReturnType<typeof hostFixture>>) {
  expect(h.unexpected).toEqual([])
  expect(h.opened).toEqual([])
  expect(h.requests.filter(req=>req.method!=='GET')).toEqual([])
  expect(h.requests.map(r=>r.path)).not.toContain('/plugins')
  expect(h.requests.map(r=>r.path)).not.toContain('/plugins/policy')
  expect(await page.content()).not.toContain(privateMarker)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(privateMarker)
}

test('插件深链只展示声明和授权摘要，触发规则与记录不暴露私有载荷',async({page})=>{
  const h=await hostFixture(page,{api:pluginApi})
  await h.goto('?plugin=sample')
  const pane=page.locator('main:visible')
  await expect(pane).toContainText(plugin.manifest.name)
  await expect(pane).toContainText(plugin.manifest.version)
  await expect(pane.locator('iframe,object,embed,webview,script')).toHaveCount(0)
  await expect(page.locator('[data-fixture-ui]')).toHaveCount(0)
  expect(h.requests.some(r=>r.path==='/plugins/sample')).toBe(true)
  await readOnly(page,h)
  await control(page,'触发器').click()
  await expect(pane).toContainText('整理书签')
  await readOnly(page,h)
  await control(page,'触发记录').click()
  await expect(pane).toContainText('核对引用')
  await readOnly(page,h)
  await control(page,'查看来源插件 sample').click()
  await expect(pane).toContainText(plugin.manifest.name)
  await readOnly(page,h)
})


test('安装清单可按名称搜索、打开授权摘要并返回，不启动进程插件',async({page})=>{
  const h=await hostFixture(page,{api:({path})=>{
    if(path==='/workspace')return {json:{...h.workspace(),capabilities:{pluginCatalog:true}}}
    if(path==='/plugins/catalog/manifests')return {json:{plugins:[plugin]}}
  }})
  await h.goto('?page=plugins')
  const query=page.getByRole('searchbox',{name:'搜索已安装插件'})
  await query.fill('不存在')
  await expect(page.getByText('没有找到匹配的插件')).toBeVisible()
  await query.fill('星港')
  await page.getByRole('button',{name:/星港工作台扩展/}).click()
  await expect(page.getByText('信任此插件')).toBeVisible()
  await control(page,'全部插件').click()
  await expect(query).toBeVisible()
  await readOnly(page,h)
})

test('插件标识 policy 不得落入会启动运行时的策略接口',async({page})=>{
  const h=await hostFixture(page,{api:pluginApi})
  await h.goto('?plugin=policy')
  await expect(page.getByRole('alert')).toContainText('插件 ID')
  await control(page,'触发器').click()
  await expect(page.locator('main:visible')).toContainText('整理书签')
  await readOnly(page,h)
})

test('插件读取失败只显示安全提示，重试同一插件时不回退演示内容',async({page})=>{
  let blocked=true
  const h=await hostFixture(page,{api:req=>req.path==='/plugins/sample'&&blocked
    ?{status:503,json:{error:privateMarker}}:pluginApi(req)})
  await h.goto('?plugin=sample')
  await expect(page.getByRole('alert')).toBeVisible()
  await readOnly(page,h)
  blocked=false
  await control(page,'重试').click()
  await expect(page.locator('main:visible')).toContainText(plugin.manifest.name)
  await readOnly(page,h)
})

test('插件只在前台按完成时间同步，慢请求不重叠，失败后手动重试恢复轮询',async({page})=>{
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')})
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'))
  const visible=(show:boolean)=>page.evaluate(show=>{
    Object.defineProperties(document,{
      hidden:{configurable:true,value:!show},
      visibilityState:{configurable:true,value:show?'visible':'hidden'},
    })
    document.dispatchEvent(new Event('visibilitychange'))
  },show)
  let release!:()=>void
  const waiting=new Promise<void>(resolve=>{release=resolve})
  let reads=0,active=0,peak=0
  const h=await hostFixture(page,{api:async({path})=>{
    if(path!=='/plugins/sample')return
    const n=++reads
    peak=Math.max(peak,++active)
    if(n===2)await waiting
    active--
    if(n===4)return {status:503,json:{error:privateMarker}}
    return {json:{...plugin,manifest:{...plugin.manifest,version:'3.1.'+n}}}
  }})
  await h.goto('?plugin=sample')
  const main=page.locator('main:visible')
  const version=(n:number)=>expect(main).toContainText('3.1.'+n)
  // Allow the lazy host shell to commit before measuring the first interval.
  await expect.poll(async()=>{
    await page.clock.runFor(100)
    return reads
  }).toBe(1)
  await version(1)
  await expect(main.getByRole('button',{name:/刷新|重试|重新加载/})).toHaveCount(0)
  await page.clock.fastForward(19_000)
  expect(reads).toBe(1)
  await page.clock.fastForward(1_000)
  await expect.poll(()=>reads).toBe(2)
  try {
    await page.clock.fastForward(25_000)
    await expect(main).toContainText(plugin.manifest.name)
    expect(reads).toBe(2)
  } finally {release()}
  await version(2)
  expect(peak).toBe(1)
  await page.clock.fastForward(19_999)
  expect(reads).toBe(2)
  await visible(false)
  await page.clock.fastForward(65_000)
  expect(reads).toBe(2)
  await visible(true)
  await version(3)
  await page.clock.fastForward(20_000)
  const retry=control(page,'重试')
  await expect(retry).toBeVisible()
  await expect(retry.locator('svg')).toHaveCount(0)
  await readOnly(page,h)
  await page.clock.fastForward(60_000)
  expect(reads).toBe(4)
  await retry.click()
  await version(5)
  await page.clock.fastForward(20_000)
  await version(6)
  expect(reads).toBe(6)
  await readOnly(page,h)
})

test('知识库切换个人与项目范围，服务端分页、组合查询和正文均不持久化',async({page})=>{
  const query='样式 & 规范'
  const h=await hostFixture(page,{api:({path,query:params})=>{
    if(path==='/memory')return {json:scopes}
    if(path==='/memory/personal'){
      if(Number(params.get('offset'))===40)return {json:{entries:[entry(41,'个人第二页')],hasMore:false}}
      return {json:{entries:Array.from({length:40},(_,i)=>entry(i+1,'个人内容 '+(i+1))),hasMore:true}}
    }
    if(decodeURIComponent(path)==='/memory/project:alpha'){
      const found=params.get('q')===query
      return {json:{entries:[found?entry(43,'组合查询命中'):entry(42,'星港范围记录')],hasMore:false}}
    }
  }})
  await h.goto('?page=knowledge')
  const pane=page.locator('main:visible')
  await expect(pane).toContainText('个人内容 1')
  await control(page,'下一页').click()
  await expect(pane).toContainText('个人第二页')
  await control(page,'记忆范围').click()
  await page.getByRole('menuitemradio',{name:'星港项目',exact:true}).click()
  await expect(pane).toContainText('星港范围记录')
  await expect(pane).not.toContainText('个人第二页')
  const field=page.getByLabel('搜索知识条目',{exact:true})
  await field.fill(query)
  await field.press('Enter')
  await expect(pane).toContainText('组合查询命中')
  await pane.getByText('组合查询命中',{exact:true}).first().click()
  const detail=page.getByRole('region',{name:'知识详情'})
  await expect(detail).toContainText('只在本窗口阅读的说明 43')
  await detail.locator('.memory-body').click({button:'right'})
  const menu=page.getByRole('menu',{name:'右键菜单'})
  await expect(menu.getByRole('menuitem',{name:'复制正文'})).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(detail).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(detail).toHaveCount(0)
  await expect(field).toHaveValue(query)
  const projectLookups=h.requests.filter(r=>decodeURIComponent(r.path)==='/memory/project:alpha')
  expect(projectLookups.at(-1)?.query.get('q')).toBe(query)
  expect(Number(projectLookups.at(-1)?.query.get('offset'))).toBe(0)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('只在本窗口阅读的说明')
  await readOnly(page,h)
})

test('知识库项目深链只读取指定范围，详情可切换标签，范围不可用时不回落个人',async({page})=>{
  const h=await hostFixture(page,{api:({path})=>{
    if(path==='/memory')return {json:scopes}
    if(decodeURIComponent(path)==='/memory/project:alpha')return {json:{
      entries:[entry(44,'项目验收约定'),entry(45,'项目预览布局')],hasMore:false,
    }}
  }})
  await h.goto('?page=knowledge&project=alpha')
  const pane=page.locator('main:visible')
  await expect(control(page,'记忆范围')).toContainText('星港项目')
  await pane.getByText('项目验收约定',{exact:true}).click()
  const detail=page.getByRole('region',{name:'知识详情'})
  await expect(detail).toContainText('只在本窗口阅读的说明 44')
  await pane.getByText('项目预览布局',{exact:true}).click()
  await expect(detail).toContainText('只在本窗口阅读的说明 45')
  await detail.getByRole('tab',{name:'项目验收约定'}).click()
  await expect(detail).toContainText('只在本窗口阅读的说明 44')
  await page.setViewportSize({width:360,height:760})
  await expect(detail).toBeInViewport()
  await expect(control(page,'关闭知识详情')).toBeInViewport()
  await h.goto('?page=knowledge&project=beta')
  await expect(pane).toContainText('记忆范围不可用')
  await expect(detail).toHaveCount(0)
  const reads=h.requests.filter(r=>r.path.startsWith('/memory/')).map(r=>decodeURIComponent(r.path))
  expect([...new Set(reads)]).toEqual(['/memory/project:alpha'])
  await readOnly(page,h)
})
