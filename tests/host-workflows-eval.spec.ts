import { expect, test, type Page } from 'playwright/test'
import { hostFixture, type MockRequest } from './helpers/hostFixture'

const flow='requirement-driven'
const root='/workflows/'+flow
const currentId='1234abcde1234abcde12',baseId='9876abcde9876abcde98'
const record=(id:string)=>({id,workflow:flow,mode:'worker',worker:'developer',case:'layout',
  baseline:id===currentId?baseId:null,status:'passed',duration:17.2,created_at:1797150000})
const section=(previous=false)=>({
  name:'developer',kind:'worker',scope:'offline_runner_validation',model:'fake',
  comparison:previous?null:{status:'improved'},
  attempts:[{
    fixture_id:'layout',outcome:'passed',wall_seconds:14,
    input:{task:'检查星港反馈文本'},worker:{status:'done',report:{verdict:'PASS'}},
    evaluation:{verdict:'pass',metrics:{tokens:409,cost_usd:null}},
    checks:{checks:[{name:'首屏布局',status:'pass'}]},
    previous_checks:[{name:'首屏布局',status:'fail'}],
    runtime_checks:[{name:'调用次数',status:'pass',observed:2,limit:4}],
    files:[{path:'layout.html',preview:'<script>window.alert(1)</script>',truncated:true}],
  }],
})
type Scenario='ready'|'wrongCase'|'differentModel'|'denied'|'empty'|'mismatchedResponse'

function service(scenario:Scenario) {
  const current=record(currentId),prior=record(baseId)
  if(scenario==='wrongCase')prior.case='colors'
  return ({method,path}:MockRequest)=>{
    if(method!=='GET')return
    if(path===root+'/validation') {
      if(scenario==='denied')return {status:503,json:{error:'评测服务离线'}}
      return {json:{package_ready:true,workers:[],integration:[],jobs:scenario==='empty'?[]:[current,prior]}}
    }
    if(path===root+'/evaluations/'+currentId)return {json:{
      job:scenario==='mismatchedResponse'?{...current,workflow:'another-workflow'}:current,stages:[section()],
    }}
    if(path===root+'/evaluations/'+baseId)return {json:{job:prior,
      stages:[{...section(true),model:scenario==='differentModel'?'independent-tool':'fake'}]}}
  }
}

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
async function launch(page:Page,scenario:Scenario) {
  const host=await hostFixture(page,{api:service(scenario)})
  await host.goto('?workflow='+flow)
  await button(page,'分析与比较').click()
  await button(page,'评测记录').click()
  const pane=page.getByRole('region',{name:'工作流评测记录'})
  await expect(pane).toBeVisible()
  await expect(pane).toContainText('可能初始化插件和 MCP 工具')
  expect(host.requests.some(r=>r.path===root+'/validation')).toBe(false)
  await button(page,'读取评测记录').click()
  return {host,pane}
}

test('仅依据同工作流、同 Worker 和案例的服务端评测比较，在窄屏展示结果并安全阅读产物',async({page})=>{
  const {host,pane}=await launch(page,'ready')
  await expect(pane.locator('.lucide-refresh-cw, [aria-label*="刷新"]')).toHaveCount(0)
  await expect(pane).toContainText('离线执行验证')
  await expect(pane).toContainText('与基准相比　有改善')
  await pane.locator('.fe-attempt>summary').click()
  await expect(pane).toContainText('基准检查')
  await expect(pane).toContainText('调用次数')
  await expect(pane).not.toContainText('USD')
  await expect(pane.locator('.fe-file a')).toHaveAttribute('href',root+'/evaluations/'+currentId+'/files/0/0/0')
  await pane.getByText('查看文本片段').click()
  await expect(pane.locator('.fe-file pre')).toHaveText('<script>window.alert(1)</script>')
  await expect(pane.locator('script')).toHaveCount(0)
  await page.setViewportSize({width:360,height:760})
  expect(await pane.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  await pane.locator('.fe-rows button').last().click()
  await expect(pane.locator('.fe-detail')).toContainText(baseId)
  await expect(pane).not.toContainText('与基准相比')
  expect(host.requests.every(r=>r.method==='GET')).toBe(true)
})

test('按需读取评测目录，定时更新与恢复可见只读取明细并保留展开项',async({page})=>{
  const original=service('ready')
  let calls=0,results=0
  const host=await hostFixture(page,{api:request=>{
    if(request.path===root+'/validation') {
      calls++
      return {json:{jobs:[record(currentId),record(baseId)],workers:[],integration:[],package_ready:true}}
    }
    if(request.path===root+'/evaluations/'+currentId)results++
    return original(request)
  }})
  await page.clock.install()
  await host.goto('?workflow='+flow+'&page=compare')
  await expect(button(page,'评测记录')).toBeVisible()
  expect(calls).toBe(0)
  await button(page,'评测记录').click()
  await page.clock.fastForward(20_200)
  expect(calls).toBe(0)
  await button(page,'读取评测记录').click()
  const pane=page.locator('.fe-page')
  await pane.locator('.fe-attempt>summary').click()
  await expect(pane.locator('.fe-rows .mod-row')).toHaveCount(2)
  await page.clock.fastForward(20_200)
  await expect.poll(()=>results).toBeGreaterThan(1)
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  expect(calls).toBe(1)
  await expect(pane.locator('.fe-detail')).toContainText(currentId)
  await expect(pane.locator('.fe-attempt[open]')).toHaveCount(1)
  expect(host.unexpected).toEqual([])
})

for(const [scenario,notice] of [
  ['wrongCase','无法确认同条件基准'],
  ['differentModel','此阶段无同条件比较结论'],
  ['mismatchedResponse','评测记录与所选任务不一致'],
  ['denied','评测服务离线'],
  ['empty','这个工作流还没有评测记录'],
] as const) {
  test('工作流评测守卫 · '+scenario,async({page})=>{
    const {host,pane}=await launch(page,scenario)
    await expect(pane).toContainText(notice)
    await expect(pane).not.toContainText('有改善')
    expect(host.requests.every(r=>r.method==='GET')).toBe(true)
    if(scenario==='wrongCase'||scenario==='mismatchedResponse')
      expect(host.requests.some(r=>r.path===root+'/evaluations/'+baseId)).toBe(false)
  })
}


test('新建草稿从后端回读，查看历史不启动验证工具，选择案例后按服务回执跟进',async({page})=>{
  const existing={id:flow,name:'按需开发',entry:'root',enabled:true,revisionHistory:true,evaluationHistory:true,
    nodes:[{name:'root',role:'root',canSpawn:[],tools:[]}],edges:[]}
  const created={...existing,id:'review-v2',name:'独立复核',draft:true,enabled:false}
  const subject='/workflows/'+created.id
  const job={...record(currentId),workflow:created.id,baseline:null,worker:'root'}
  let sent=false,started=false
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workflow-templates')return {json:{templates:sent?[existing,created]:[existing]}}
    if(r.path==='/workflows/create'){
      expect(r.body).toEqual({name:created.name,id:created.id,requirement:'逐项检查证据',source_id:flow})
      sent=true
      return {json:created,status:201}
    }
    if(r.path===subject+'/history')return {json:{revisions:[{id:created.id,baseId:flow,version:2}]}}
    if(r.path===subject+'/definition'||r.path===root+'/definition')return {json:{
      entry:'root',version:r.path===subject+'/definition'?2:1,workers:{root:{role:'入口说明'}},
    }}
    if(r.path===subject+'/validation')return {json:{workers:[{name:'root',standalone:true,missing_tools:[],
       cases:[{id:'layout',task:'测量主内容区'}]}],package_ready:false}}
    if(r.path===subject+'/evaluations') {
      if(r.method==='GET')return {json:{jobs:started?[job]:[]}}
      expect(r.body).toEqual({mode:'worker',worker:'root',case:'layout'})
      started=true
      return {json:{...job,status:'running'},status:202}
    }
    if(r.path===subject+'/evaluations/'+currentId)return {json:{job,stages:[section()]}}
  }})
  await h.goto('?workflow='+flow)
  await button(page,'新建工作流').click()
  await page.getByLabel('工作流名称',{exact:true}).fill(created.name)
  await page.getByLabel('工作流 ID',{exact:true}).fill(created.id)
  await page.getByLabel('入口指令',{exact:true}).fill('逐项检查证据')
  await button(page,'保存草稿').click()
  await expect(button(page,'选择工作流')).toContainText(created.name)
  await expect(button(page,'启用此版本')).toBeVisible()
  await button(page,'分析与比较').click()
  await button(page,'评测记录').click()
  await expect(page.getByText('这个工作流还没有评测记录。')).toBeVisible()
  expect(h.requests.some(r=>r.path.endsWith('/validation'))).toBe(false)
  await button(page,'新建评测').click()
  await expect(page.getByText('测量主内容区')).toBeVisible()
  await button(page,'开始评测').click()
  await expect(page.locator('.fe-detail')).toContainText(currentId)
  await expect(page.locator('.fe-detail')).toContainText('离线执行验证')
  expect(h.requests.filter(r=>r.method==='POST').map(r=>r.path)).toEqual(['/workflows/create',subject+'/evaluations'])
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(/逐项检查证据|测量主内容区|独立复核/)
  expect(h.unexpected).toEqual([])
})
