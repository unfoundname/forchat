import {test,expect,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'
import {requirementRows} from '../src/forchat/records/requirementRows'

const source={sessionId:'session-b',messageId:'m-000000000003',excerpt:'通知只展示一次'}
const note={id:'req-123',title:'去掉重复通知',description:'同一条通知不要重复弹出。',status:'proposed',createdAt:1797150000,source,runIds:[]}
const task={id:'task-fiction',title:'首页标记',description:'保持首页状态一致',acceptance:'切换账号后刷新',status:'confirmed',createdAt:1797150020,runIds:['run-beta','missing-archive']}
const root=(page:Page)=>page.getByRole('region',{name:'项目需求',exact:true})
const button=(page:Page,name:string)=>root(page).getByRole('button',{name,exact:true})

test('只接受真实来源与状态，畸形记录不能变成空需求或已确认项目',()=>{
  expect(requirementRows({requirements:[note,task]}).requirements.map(r=>r.status)).toEqual(['proposed','confirmed'])
  for(const raw of [null,{},[null],[note,note],[{...note,status:'approved'}],[{...note,source:{messageId:'missing-session'}}]]){
    expect(()=>requirementRows({requirements:raw})).toThrow('需求记录不完整')
  }
})

test('真实项目需求按原句定位并保留右侧筛选，隐藏其它项目运行和不可用的来源',async({page})=>{
  const h=await hostFixture(page,{api:r=>r.path==='/projects/alpha/requirements'?{json:{
    requirements:[task,note,{...note,id:'req-x',title:'无效旧链接',source:{...source,sessionId:'session-c'}}],
    extraction:{status:'done'}
  }}:undefined})
  await h.goto('?project=alpha&page=requirements')
  const pane=root(page)
  await expect(pane).toContainText('3 项需求')
  await pane.getByRole('button',{name:/首页标记/}).click()
  await expect(pane).toContainText('切换账号后刷新')
  await expect(pane).toContainText('run-beta　当前项目中没有此运行')
  await expect(button(page,'拓扑')).toHaveCount(0)
  await pane.getByRole('button',{name:/无效旧链接/}).click()
  await expect(button(page,'来源会话不可用')).toBeDisabled()
  await button(page,'筛选确认状态').click()
  await page.getByRole('menuitemradio',{name:'待确认',exact:true}).click()
  const search=page.getByLabel('搜索项目需求')
  await search.fill('通知修订 重复')
  await expect(pane).toContainText('1 项需求')
  await pane.getByRole('button',{name:/去掉重复通知/}).click()
  await expect(pane).toContainText(source.excerpt)
  await button(page,'定位来源消息').click()
  await expect(page.locator('.session-head:visible h1')).toHaveText('通知修订')
  await expect(page.locator('[data-message-id="m-000000000003"]:visible')).toBeInViewport()
  await expect(search).toHaveValue('通知修订 重复')
  await expect(pane).toContainText(source.excerpt)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('去掉重复通知')
  expect(h.requests.every(r=>r.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})


test('需求与独验共用本轮验收项，保留派工时的预期，机器检查和用户验收另行显示',async({page})=>{
  const planned={name:'读数',stage:'dispatch',setup:'打开项目',expected:'能读取数据',requiredImage:'.screenshots/initial.png'}
  const extra={name:'空结果',stage:'integration',setup:'无记录',expected:'显示空状态',
    reportedStatus:'passed',observation:'本次交回的实测结果'}
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/projects/beta/requirements')return {json:{requirements:[task]}}
    if(r.path==='/runs/run-beta/graph')return {json:{
      revision:'1',finished:true,executor_status:'finished',timeline:[],nodes:[
        {id:'root',workId:'root',parent:null,name:'项目协调',task:'合并结果',status:'done',delivery:2,
          acceptanceCases:[planned,extra]},
        {id:'work',workId:'root/load',parent:'root',name:'读数实现',task:'实现读数',status:'done',delivery:1},
        {id:'verify',template:'reviewer',parent:'root',name:'交付复核',task:'复核读数',status:'done',delivery:1,
          acceptanceCases:[{...planned,stage:'review',reportedStatus:'passed',observation:'独验读到两条'}]},
      ]}}
  }})
  await h.goto('?project=beta&page=requirements')
  const pane=root(page)
  await pane.getByRole('button',{name:/首页标记/}).click()
  await button(page,'查看分工').click()
  await expect(pane.locator('.hr-worker')).toHaveCount(2)
  await pane.locator('.hr-worker').first().click()
  await pane.locator('.fc-acceptance summary').click()
  await expect(pane.locator('.fc-acceptance')).toContainText('派工约定')
  await expect(pane.locator('.fc-acceptance')).toContainText('尚未回报')
  await expect(pane.locator('.fc-acceptance')).toContainText('整合增补')
  await expect(pane.locator('.fc-acceptance')).toContainText('本次交回的实测结果')
  await expect(pane.locator('.fc-acceptance')).not.toContainText('用户已验收')
  await button(page,'拓扑').click()
  await page.locator('.live-graph [data-instance="verify"]:visible').first().click()
  const detail=page.getByRole('region',{name:'实例详情'})
  await detail.locator('.fc-acceptance summary').click()
  await expect(detail).toContainText('独验范围')
  await expect(detail).toContainText('独验读到两条')
  await expect(detail).not.toContainText('本次交回的实测结果')
  await page.getByRole('button',{name:'关闭运行详情',exact:true}).click()
  await expect(page.locator('.live-status:visible')).toContainText('3 个实例')
  await page.getByRole('button',{name:'需求视角',exact:true}).click()
  await expect(page.locator('.live-status:visible')).toContainText('2 项需求')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('独验读到两条')
  expect(h.unexpected).toEqual([])
})

test('按需查看运行分工，递归同名实例保持独立，要求与运行状态分开',async({page})=>{
  await page.setViewportSize({width:340,height:740})
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/projects/beta/requirements')return {json:{requirements:[task],extraction:{status:'running'}}}
    if(r.path==='/runs/run-beta/graph')return {json:{
      revision:'1',finished:true,executor_status:'finished',timeline:[],
      nodes:[{id:'one',parent:null,name:'协调',task:'汇总需求',status:'done',delivery:1},
        {id:'two',parent:'one',name:'协调',task:'拆分交付',status:'done',delivery:2},
        {id:'three',parent:'two',name:'协调',task:'校对交付',status:'failed',delivery:1}],
    }}
  }})
  await h.goto('?project=beta&page=requirements')
  const pane=root(page)
  await expect(pane).toContainText('服务端正在整理需求')
  await pane.getByRole('button',{name:/首页标记/}).click()
  await expect(pane).toContainText('已确认')
  await expect(pane).toContainText('整理山谷资料')
  expect(h.requests.some(r=>r.path.endsWith('/graph'))).toBe(false)
  await button(page,'查看分工').click()
  await expect(pane.locator('[data-instance]')).toHaveCount(3)
  await expect(pane.locator('[data-instance="two"]')).toContainText('第 2 轮交付')
  await expect(pane.locator('[data-instance="three"]')).toContainText('失败')
  await button(page,'收起协调 02的下级').click()
  await expect(pane.locator('[data-instance="three"]')).toHaveCount(0)
  await button(page,'展开协调 02的下级').click()
  await expect(pane.locator('[data-instance="three"]')).toHaveCount(1)
  expect(await pane.locator('.hr-rows').evaluate(e=>e.scrollWidth-e.clientWidth)).toBeLessThanOrEqual(2)
  await button(page,'拓扑').click()
  await expect(page.locator('.live-graph[data-run-id="run-beta"]:visible')).toHaveCount(1)
  expect(h.requests.every(r=>r.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('服务失败可手动重读，多页需求可展开并用筛选返回真实条目',async({page})=>{
  let fail=true
  const rows=Array.from({length:130},(_,n)=>({...note,id:'item-'+n,title:'修改项 '+(n+1)}))
  const h=await hostFixture(page,{api:r=>r.path==='/projects/alpha/requirements'?
    fail?{status:503,json:{error:'服务暂时不可用'}}:{json:{requirements:rows,extraction:{status:'idle'}}}:undefined})
  await h.goto('?project=alpha&page=requirements')
  const pane=root(page)
  await expect(pane.getByRole('alert')).toContainText('服务暂时不可用')
  fail=false
  await button(page,'重新读取').click()
  await expect(pane).toContainText('130 项需求')
  await expect(pane.locator('[data-requirement]')).toHaveCount(60)
  await button(page,'显示更多需求').click()
  await expect(pane.locator('[data-requirement]')).toHaveCount(120)
  await page.getByLabel('搜索项目需求').fill('item-129')
  await expect(pane.locator('[data-requirement]')).toHaveCount(1)
  await expect(pane).toContainText('修改项 130')
  expect(h.requests.every(r=>r.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('需求自动同步，不提供常驻刷新；请求未完成和预览隐藏时不额外读取',async({page})=>{
  await page.clock.install()
  let calls=0
  let finish!:()=>void
  const gate=new Promise<void>(resolve=>{finish=resolve})
  const h=await hostFixture(page,{api:async r=>{
    if(r.path!=='/projects/alpha/requirements')return
    const iteration=++calls
    if(iteration===2)await gate
    return {json:{requirements:[{...note,description:'当前说明 '+iteration}],extraction:{status:'done'}}}
  }})
  await h.goto('?project=alpha&page=requirements')
  const pane=root(page)
  await pane.getByRole('button',{name:/去掉重复通知/}).click()
  await expect(pane).toContainText('当前说明 1')
  await expect(pane.getByRole('button',{name:/刷新|重新读取/})).toHaveCount(0)
  await page.clock.fastForward(9000)
  await expect.poll(()=>calls).toBe(2)
  await page.clock.fastForward(24000)
  expect(calls).toBe(2)
  finish()
  await expect(pane).toContainText('当前说明 2')
  await page.getByRole('button',{name:'收起预览区',exact:true}).click()
  await expect(pane).toHaveCount(0)
  await page.clock.fastForward(25000)
  expect(calls).toBe(2)
  await page.getByRole('button',{name:'展开项目工作区'}).click()
  await expect(pane).toContainText('当前说明 3')
  expect(h.requests.every(r=>r.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})
