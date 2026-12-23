import {test,expect,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const charge={requests:12,hit:700,miss:100,unknown:0,output:56,input:800,tokens:856,hitRate:.875,
  costs:{CNY:2.4},complete:true,missing:0,unpriced:0}
const ops={execution:{ok:5,failed:1},actions:{command_failed:2},seconds:90,paired:6,successRate:5/6,byTool:[],unpaired:0}
const worker={id:'w1',template:'root',delivery:1,phase:'waiting',currentTarget:'w2',running:true,currentTool:'wait',
  phaseSeconds:350,singleSeconds:204,accounted:420,verdicts:{},times:{waiting:350,tools:70},repairs:0,repairSources:{},
  follows:0,usage:charge,models:[{...charge,model:'fixture'}],tools:ops,peakChildren:2,
  deliveries:[{number:1,usage:charge,phases:[{...charge,name:'first'}]}],issues:[{at:23}],packages:[],waits:[]}
const run={id:'run-beta',status:'running',firstDispatch:75,running:2,peak:2,queued:0,elapsed:625,active:true,usage:charge,
  budget:{limit:60,exposure:40.76,remaining:19.24,peak:59.89,inFlight:5.37,unconfirmed:23.4},
  capacity:{running:1,available:3},tools:ops,workers:[worker],findings:[{worker:'w1',kind:'waiting',target:'w2',seconds:204}]}
const ledger={project:null,period:'all',indexing:false,errors:0,usage:charge,
  hours:[{hour:'2026-12-18T09',usage:charge}],
  runs:[{id:run.id,started_at:10,name:'整理资料',status:'running',project:'beta',usage:charge}],
  models:[{name:'fixture',usage:charge}],days:[{date:'2026-12-18',usage:charge}],
  projects:[{id:'beta',name:'山谷项目',usage:charge}]}
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const rate={passed:1,total:2,rate:.5}

async function setup(page:Page){
  const h=await hostFixture(page,{api:({path,query})=>{
    if(path==='/workspace')return {json:{...h.workspace(),capabilities:{runDiagnostics:true}}}
    if(path==='/runs/run-beta/diagnostics')return {json:run}
    if(path==='/insights/expenses'||path==='/projects/beta/expenses'){
      const period=query.get('period')
      return {json:{...ledger,project:path.includes('beta')?'beta':null,period,
        usage:period==='today'?{...charge,complete:false,costs:{},unpriced:12}:charge}}
    }
    if(path==='/runs/run-beta/workers/w1/history'&&query.get('issues')==='1')return {json:{events:[
      {type:'tool_result',traceIndex:3,tool:'bash',ts:1234,delivery:1,action_result:'command_failed',
        tool_execution:'ok',arguments:{command:'test-negative'},result:'expected sample failure',exitCode:1},
    ]}}
    if(path==='/workflows/requirement-driven/performance')return {json:{id:'requirement-driven',version:1,
      indexing:false,errors:0,templates:{root:{
        samples:2,runs:2,firstReview:rate,firstPass:{total:2,passed:2,rate:1},finalPass:rate,
        avgRepairs:1.5,avgFollowups:2,avgElapsed:140,avgActive:116,avgCosts:[{amount:.12,currency:'CNY',samples:2}],
        reviewsGiven:0,lead:{samples:2,avgChildren:2,avgPeak:2,avgWait:9,childPass:rate},groups:[],models:[],recent:[],
      }}}}
    if(path==='/workflows/requirement-driven/nodes/root')return {json:{name:'root',version:1,effective:{}}}
  }})
  return h
}

test('在运行拓扑查看诊断、费用、分轮回执和原始输入后可回到相同节点',async({page})=>{
  const h=await setup(page)
  await h.goto('?project=beta&session=session-c&run=run-beta&page=diagnostics')
  const sheet=page.locator('.obs-sheet')
  await expect(sheet).toContainText('正在等 w2')
  await expect(sheet).toContainText('83.33%')
  await button(page,'费用明细').click()
  const budget=sheet.getByRole('group',{name:'本轮预算'})
  await expect(budget).toContainText('US$40.76')
  await expect(budget).toContainText('US$19.24')
  await expect(budget).toContainText('US$23.40')
  await expect(budget).toContainText('US$5.37')
  await expect(sheet).toContainText('87.5%')
  await page.locator('button.obs-bill-row').click()
  await expect(sheet).toContainText('第 1 轮交付')
  await page.getByText('查看异常和未通过项',{exact:true}).click()
  await button(page,'检查与命令').click()
  await page.locator('.obs-issues details summary').click()
  await expect(sheet).toContainText('expected sample failure')
  await expect(sheet).toContainText('退出码 1')
  await button(page,'查看原记录').click()
  await expect(page.locator('.live-details')).toContainText('w1')
  expect(h.unexpected).toEqual([])
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('expected sample failure')
})

test('全局账单按服务端时段切换，缺失金额不显示为零，点运行返回调度拓扑',async({page})=>{
  const h=await setup(page)
  await h.goto()
  await button(page,'费用统计').click()
  const summary=page.locator('.obs-board .obs-bill')
  await expect(summary).toContainText('¥2.40')
  const heat=page.getByRole('region',{name:'每小时用量'})
  await expect(heat.locator('.obs-hours button:not(:disabled)')).toHaveCount(1)
  await expect(heat.locator('.obs-heat-readout')).toContainText('2026-12-18 09:00')
  await heat.getByRole('button',{name:'缓存命中率',exact:true}).click()
  await expect(heat.locator('.obs-heat-readout')).toContainText('87.5%')
  await button(page,'今天').click()
  await expect(summary).toContainText('费用未知')
  await expect(summary).not.toContainText('¥0')
  await button(page,'全部').click()
  await page.locator('button.obs-row').filter({hasText:'山谷项目'}).click()
  await expect(page.locator('.obs-board')).toContainText('运行明细')
  await page.locator('.obs-board button.obs-row').first().click()
  await expect(page.locator('.live-graph:visible').first()).toHaveAttribute('data-run-id','run-beta')
  expect(h.unexpected).toEqual([])
})

test('诊断与两层费用在同一滚动区，隐藏列和调整列宽均不修改业务记录',async({page})=>{
  const h=await setup(page)
  await h.goto('?project=beta&session=session-c&run=run-beta&page=diagnostics')
  const sheet=page.locator('.obs-scroll').first()
  await expect(sheet.locator('[data-chapter]')).toHaveCount(3)
  const ledger=sheet.getByRole('region',{name:'Worker 用量'})
  await expect(ledger.locator('button.obs-bill-row [data-col]')).toHaveCount(5)
  await expect(ledger.locator('[data-col=id]')).toHaveCount(0)
  await button(page,'选择显示列').click()
  await page.getByRole('menuitemcheckbox',{name:'编号',exact:true}).click()
  await expect(ledger.locator('[data-col=id]')).toHaveText('w1')
  await button(page,'选择显示列').click()
  await page.getByRole('menuitemcheckbox',{name:'Token',exact:true}).click()
  await expect(ledger.locator('[data-col=tokens]')).toHaveCount(0)
  await expect(ledger.locator('[data-col=rate]')).toHaveText('87.5%')
  const handle=ledger.getByRole('separator',{name:'调整名称列宽'})
  const initial=(await ledger.locator('[data-col=name]').boundingBox())!.width
  await handle.press('ArrowRight')
  await expect.poll(async()=> (await ledger.locator('[data-col=name]').boundingBox())!.width).toBeGreaterThan(initial)
  await page.reload()
  await expect(ledger.locator('[data-col=id]')).toHaveText('w1')
  await expect(ledger.locator('[data-col=tokens]')).toHaveCount(0)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('能力评价区分首轮交付、独验和无样本，不推断分数',async({page})=>{
  const h=await setup(page)
  await h.goto('?workflow=requirement-driven&page=workers')
  await button(page,'能力评价').click()
  await expect(page.locator('.obs-compare')).toContainText('暂无可比样本')
  await page.locator('button.obs-band').filter({hasText:'root'}).click()
  const side=page.locator('.obs-profile')
  await expect(side).toContainText('50% (1/2)')
  await expect(side).toContainText('100% (2/2)')
  await expect(side).toContainText('平均直属并发峰值')
  expect(h.unexpected).toEqual([])
})

test('设备授权要先选具体检查并确认，撤销和使用状态来自后端',async({page})=>{
  let next:string|null=null
  const calls:unknown[]=[]
  const check={id:'script-key',name:'音频回环',script:'checks/audio.mjs'}
  const target=()=>({delivery:1,scope:'test-scope',checks:[check],next})
  const h=await hostFixture(page,{api:({path,body,method})=>{
    if(path==='/workspace')return {json:{...h.workspace(),capabilities:{runDiagnostics:true}}}
    if(path==='/projects/beta/expenses')return {json:{...ledger,project:'beta'}}
    if(path==='/runs/run-beta/diagnostics')return {json:{...run,workers:[{...worker,
      mergeChecks:[{at:22,delivery:1,name:'权限拒绝',status:'check_failed',commit:'bca034321234'}]}],testMedia:{w1:target()}}}
    if(path==='/runs/run-beta/test-media'&&method==='POST'){
      calls.push(body)
      next=body.allow?body.check:null
      return {json:target()}
    }
  }})
  await h.goto('?project=beta&session=session-c&run=run-beta&page=diagnostics')
  await page.locator('button.obs-bill-row').click()
  await expect(page.getByRole('region',{name:'合入预检'})).toContainText('未通过')
  const area=page.getByRole('region',{name:'测试设备'})
  await expect(area).toContainText('合成')
  await button(page,'选择测试设备').click()
  await area.getByRole('combobox').selectOption('script-key')
  await expect(area).toContainText('checks/audio.mjs')
  expect(calls).toEqual([])
  await button(page,'仅允许下一次').click()
  await expect(area).toContainText('等待执行')
  await button(page,'撤销授权').click()
  await expect(area).not.toContainText('等待执行')
  expect(calls).toEqual([true,false].map(allow=>({worker:'w1',scope:'test-scope',check:'script-key',allow})))
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('script-key')
  expect(h.unexpected).toEqual([])
})
