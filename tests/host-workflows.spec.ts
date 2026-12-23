import {expect,test,type Page} from 'playwright/test'
import {hostFixture,type MockRequest} from './helpers/hostFixture'

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const root='/workflows/requirement-driven'
const sampleNode={name:'developer',version:1,baseDigest:'abc123abc123',
  raw:{use:'ui'},effective:{role:'先检查小屏',tools:['read','mcp__local__read'],skills:['layout'],
    can_spawn:['developer'],hooks:{after:'validate'}},inherited:{role:'基础模板'}}

function api({path,method}:MockRequest) {
  if(method!=='GET')return
  if(path===root+'/nodes/developer')return {json:sampleNode}
  if(path==='/workflows/reusable-workers')return {json:{workers:[{name:'ui',description:'排版复核',cases:['test-a']}]}}
  if(path==='/workflows')return {json:{workflows:[{name:'需求驱动',id:'requirement-driven',version:'1',
    baseId:'project-maintenance',baseDigest:'base-27',diff:'- prior\n+ current',enabled:true}]}}
  if(path===root+'/definition'||path==='/workflows/project-maintenance/definition')
    return {json:{entry:'root',workers:{root:{role:path===root+'/definition'?'先行复检':'评审'}}}}
}

test('只读编排保留真实自派发边和节点详情，切换 Worker 库甄别本地引用',async({page})=>{
  const host=await hostFixture(page,{api})
  await host.goto('?workflow=requirement-driven')
  await expect(page.locator('.dc-node')).toHaveCount(2)
  await expect(page.locator('.dc-wire[data-self=true]')).toHaveCount(1)
  await expect(page.locator('.dc-repeat')).toHaveText('可自派发')
  await button(page,'developer').click()
  const inspector=page.locator('.fc-wf-inspector')
  await expect(inspector.locator('.lucide-refresh-cw, [aria-label*="刷新"], [aria-label*="重新读取"]')).toHaveCount(0)
  await expect(inspector).toContainText('先检查小屏')
  await expect(inspector).toContainText('abc123abc123')
  await expect(inspector).toContainText('mcp__local__read')
  await expect(inspector).not.toContainText('undefined')
  await button(page,'Worker 库').click()
  await expect(page.locator('.fc-wf-list .mod-row')).toHaveCount(2)
  await button(page,'可复用').click()
  await page.locator('.fc-wf-list summary').click()
  await expect(page.locator('.fc-wf-list')).toContainText('test-a')
  await page.setViewportSize({width:320,height:690})
  await expect(button(page,'分析与比较')).toBeInViewport()
  expect(await page.locator('.wf-header').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(host.requests.every(r=>r.method==='GET')).toBe(true)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('先检查小屏')
  expect(host.unexpected).toEqual([])
})


test('模板数、执行并发与活跃上限各自使用服务端数据',async({page})=>{
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workflow-templates')return {json:{templates:[{
      id:'sample',name:'容量样例',entry:'root',enabled:true,version:2,
      limits:{max_workers:24,max_concurrent:8,max_depth:4},
      nodes:[{name:'root',canSpawn:['work']},{name:'work',canSpawn:['work']}],edges:[],
    }]}}
  }})
  await h.goto('?workflow=sample')
  const footer=page.locator('.dc-footer')
  await expect(footer).toContainText('2 个 Worker 模板')
  await expect(footer).toContainText('并发执行 8')
  await expect(footer).toContainText('活跃上限 24')
  await expect(footer).not.toContainText('累计上限')
  await page.setViewportSize({width:320,height:760})
  expect(await footer.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(h.unexpected).toEqual([])
})

test('服务端基准标识及修订原文原样呈现，生效定义比较不编造历史',async({page})=>{
  const host=await hostFixture(page,{api})
  await host.goto('?workflow=requirement-driven&page=compare')
  const pane=page.getByRole('region',{name:'工作流版本比较'})
  await expect(pane).toContainText('base-27')
  await expect(pane).toContainText('project-maintenance')
  await expect(pane).toContainText('- prior\n+ current',{useInnerText:true})
  await expect(pane.locator('.fc-wf-pair pre')).toHaveText(['评审','先行复检'])
  await page.getByLabel('搜索定义差异').fill('不存在的字段')
  await expect(pane).toContainText('没有匹配的差异')
  expect(host.requests.every(r=>r.method==='GET')).toBe(true)
  expect(host.unexpected).toEqual([])
})

test('同名但版本不符的节点不能在当前工作流中显示',async({page})=>{
  const host=await hostFixture(page,{api:r=>r.path===root+'/nodes/developer'?{json:{...sampleNode,version:2}}:undefined})
  await host.goto('?workflow=requirement-driven')
  await button(page,'developer').click()
  await expect(page.locator('.fc-wf-inspector [role=alert]')).toContainText('版本已变化')
  await expect(page.locator('.fc-wf-inspector')).not.toContainText('先检查小屏')
  expect(host.unexpected).toEqual([])
})

test('失效深链不会悄悄展示其他定义，明确切换后显示真实目录',async({page})=>{
  const host=await hostFixture(page)
  await host.goto('?workflow=missing')
  await expect(page.locator('main')).toContainText('工作流不在当前服务目录中')
  await expect(page.locator('.dc-node')).toHaveCount(0)
  await button(page,'选择工作流').click()
  await page.getByRole('menuitemradio',{name:/retired/}).click()
  await expect(page.locator('.fc-wf-header')).toContainText('未启用')
  await expect(page.locator('.dc-node')).toHaveCount(2)
  expect(host.requests.every(r=>r.method==='GET')).toBe(true)
})

test('在读取节点详情时每 20 秒自动更新，保留阅读位置且隐藏后暂停，失败提供文字重试',async({page})=>{
  let round=0
  let fail=false
  let release!:()=>void
  const wait=new Promise<void>(resolve=>{release=resolve})
  const host=await hostFixture(page,{api:async({path})=>{
    if(path!==root+'/nodes/developer')return
    const n=++round
    if(n===2)await wait
    if(fail)return {status:503,json:{error:'节点读取暂不可用'}}
    return {json:{...sampleNode,baseDigest:'revision-'+n,effective:{role:'编辑步骤。'.repeat(800)}}}
  }})
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')})
  await host.goto('?workflow=requirement-driven')
  await expect(button(page,'developer')).toBeVisible()
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'))
  await button(page,'developer').click()
  const detail=page.locator('.fc-wf-inspector .mod-scroll')
  await expect(detail).toContainText('revision-1')
  await detail.evaluate(el=>el.scrollTop=115)
  const setVisible=(visible:boolean)=>page.evaluate(on=>{
    Object.defineProperties(document,{
      hidden:{configurable:true,value:!on},
      visibilityState:{configurable:true,value:on?'visible':'hidden'},
    })
    document.dispatchEvent(new Event('visibilitychange'))
  },visible)
  await page.clock.fastForward(19_999)
  expect(round).toBe(1)
  await page.clock.fastForward(1)
  await expect.poll(()=>round).toBe(2)
  await page.clock.fastForward(21_000)
  expect(round).toBe(2)
  release()
  await expect(detail).toContainText('revision-2')
  await expect.poll(()=>detail.evaluate(el=>el.scrollTop)).toBe(115)
  await setVisible(false)
  await page.clock.fastForward(60_000)
  expect(round).toBe(2)
  fail=true
  await setVisible(true)
  await expect(detail).toContainText('节点读取暂不可用')
  await expect(detail).toContainText('revision-2')
  const retry=detail.getByRole('button',{name:'重试',exact:true})
  await expect(retry.locator('svg')).toHaveCount(0)
  fail=false
  await retry.click()
  await expect(detail).toContainText('revision-4')
  await expect(retry).toHaveCount(0)
  expect(host.unexpected).toEqual([])
})
