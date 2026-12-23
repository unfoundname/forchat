import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const hit=(page:Page,name:string)=>page.getByRole('button',{name,exact:true}).click()

test('空筛选保留框架，自定义分界线和状态栏均不随条目数跳动',async({page})=>{
  const h=await hostFixture(page)
  await h.goto()
  const divider=page.getByRole('separator',{name:'调整拓扑和列表高度'})
  const bar=page.locator('.run-toolbar:visible')
  await expect(divider).toBeVisible()
  const y=async()=>(await bar.boundingBox())!.y
  const before=await y()
  await bar.getByRole('button',{name:/异常/}).click()
  await expect(page.getByText(/没有匹配的运行记录/)).toBeVisible()
  expect(await y()).toBeCloseTo(before,1)
  await divider.press('ArrowDown')
  const moved=await y()
  expect(moved).toBeGreaterThan(before)
  await hit(page,'清除筛选')
  expect(await y()).toBeCloseTo(moved,1)
  await divider.press('Home')
  expect(await y()).toBeCloseTo(before,1)
  expect(h.unexpected).toEqual([])
})

test('需求和检验子节点同屏，悬停高亮连线，展开才读核对过的参数和 Markdown',async({page})=>{
  const event={type:'tool_call',worker_id:'qa',tool:'bash',ts:120,traceIndex:7,delivery:1}
  const report={type:'report',worker_id:'qa',ts:123,traceIndex:8,delivery:1,verdict:'PASS'}
  const h=await hostFixture(page,{api:({path,query})=>{
    if(path==='/runs/run-beta/graph')return {json:{revision:'same.1',finished:true,executor_status:'finished',
      workCounts:{product:1,inspection:1},nodes:[
        {id:'root',name:'统筹',status:'done',template:'root',workId:'root',task:'实现列表'},
        {id:'qa',parent:'root',workId:'root/@review-audit',workKind:'inspection',reviewOf:'root',status:'done',
          delivery:1,template:'reviewer',task:'检查列表',modelChoice:'compatible:verify',
          executionScope:{id:'scope-a',loop:'review-only',pipeline:['activity','cost'],tools:['read','report'],
            terminal:'powershell',compression:'standard',released:true}}],timeline:[event,report]}}
    if(path==='/runs/run-beta/workers/qa/history'){
      const detail=query.get('index')==='7'?{...event,arguments:{command:'npm test'}}:
        {...report,report:{summary:'## 检验结果\n\n**通过**\n\n```sh\nnpm test\n```'}}
      return {json:{event:detail,fullTool:true,source:{file:'events.jsonl',line:37}}}
    }
  }})
  await h.goto('?project=beta&session=session-c&run=run-beta&page=graph')
  const live=page.locator('.live-graph:visible')
  await expect(live.getByText(/1 项需求 · 1 项检验 · 2 个实例/)).toBeVisible()
  const check=live.locator('[data-instance="qa"]')
  await check.hover()
  await expect(live.locator('.wire.highlighted')).toHaveCount(1)
  await check.click()
  const panel=live.locator('.live-details')
  await expect(panel.locator('.fc-instance-meta')).toContainText('compatible:verify')
  expect(h.requests.filter(r=>r.query.get('view')==='trace')).toHaveLength(0)
  await expect(panel.locator('.fc-instance-meta')).toContainText('review-only')
  await panel.getByText('执行范围',{exact:true}).click()
  await expect(panel.getByText('activity → cost')).toBeVisible()
  await expect(panel.getByText('已释放',{exact:true})).toBeVisible()
  await expect(panel.locator('.fc-scope-view')).toContainText('read')
  await panel.locator('[data-event=tool_call] summary').click()
  await expect(panel.locator('[data-event=tool_call] pre')).toContainText('npm test')
  await panel.locator('[data-event=report] summary').first().click()
  await expect(panel.getByRole('heading',{name:'检验结果'})).toBeVisible()
  await expect(panel.locator('[data-event=report] .message-text pre')).toHaveText('npm test')
  expect(h.unexpected).toEqual([])
})

test('多个供应商按模板分配，密钥只提交到后端且不会落到界面偏好里',async({page})=>{
  const secret='key-only-in-test'
  let settings:any={model:'core',has_api_key:true,vision:true,model_revision:'rev1',
    chat_providers:[
      {id:'deepseek',name:'DeepSeek',models:['core'],base_url:'https://example.test',has_api_key:true},
      {id:'compatible',name:'兼容服务',models:[],base_url:'',has_api_key:false}],
    worker_models:{default:'deepseek:core',allowed:['deepseek:core'],templates:{}}}
  let written:any
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{settings:true}}}
    if(r.path==='/settings'){
      if(r.method==='POST'){
        written=r.body
        settings={...settings,worker_models:r.body.worker_models,model_revision:'rev2',
          chat_providers:[settings.chat_providers[0],{...settings.chat_providers[1],...r.body.provider_updates[0],
            has_api_key:true,api_key:undefined}]}
      }
      return {json:settings}
    }
  }})
  await h.goto()
  await hit(page,'设置')
  const field=(name:string)=>page.getByLabel(name,{exact:true})
  await expect(page.getByRole('checkbox',{name:'模型读图'})).toHaveCount(0)
  await page.getByRole('combobox',{name:'供应商',exact:true}).selectOption('compatible')
  await field('API 地址').fill('http://127.0.0.1:7890/v1')
  await field('模型密钥').fill(secret)
  await field('模型 ID').fill('verify')
  await hit(page,'添加模型')
  await page.getByText('按 Worker 模板分配').click()
  await field('developer 的默认模型').selectOption('compatible:verify')
  await hit(page,'保存运行设置')
  await expect(field('模型密钥')).toHaveValue('')
  expect(written.worker_models.templates['requirement-driven'].developer).toBe('compatible:verify')
  expect(written.provider_updates[0].api_key).toBe(secret)
  expect(written.model_revision).toBe('rev1')
  await hit(page,'关闭对话框')
  await hit(page,'设置')
  await page.getByText('按 Worker 模板分配').click()
  await expect(field('developer 的默认模型')).toHaveValue('compatible:verify')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(secret)
  expect(h.unexpected).toEqual([])
})
