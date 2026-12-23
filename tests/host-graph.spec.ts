import { test,expect } from 'playwright/test'
import { mergeGraph, type RunGraph } from '../src/forchat/graph/useRunGraph'
import { eventDescription,projectGraph } from '../src/forchat/graph/projection'
import { hostFixture } from './helpers/hostFixture'

test('返修轮次未重新命名时用本需求的派工名，保留原实例编号和模板',()=>{
  const graph=projectGraph('revision',[
    {id:'one',template:'root',workId:'root'},
    {id:'two',template:'work',workId:'root/foundation-core',name:null,parent:'one',delivery:3},
    {id:'three',template:'work',workId:'root/foundation-core/entry',name:'接线',parent:'two'},
  ])
  expect(graph.instances?.get('two')).toMatchObject({id:'two',name:'foundation-core',template:'work',delivery:3})
  expect(graph.instances?.get('three')?.name).toBe('接线')
})

const nodes=[
  {id:'one',template:'self',name:'协调',task:'统筹归档',parent:null,status:'running',delivery:1},
  {id:'two',template:'self',name:'协调',task:'审核目录',parent:'one',status:'running',delivery:1},
  {id:'three',template:'self',name:'协调',task:'验证目录',parent:'two',status:'failed',delivery:1},
]
const start:RunGraph={revision:'version-a.3',finished:false,executor_status:'running',nodes,
  delivery:{root:'one',report_file:null,verdict:null},timeline:[
    {ts:1700000000,type:'worker_started',worker_id:'one',delivery:1,detail:'启动归档'},
    {ts:1700000001,type:'report_rejected',worker_id:'three',delivery:1,detail:'内容尚不完整'},
  ]}
const next:RunGraph={revision:'version-a.5',append_to:start.revision,finished:false,executor_status:'paused',
  nodes:nodes.map(n=>n.id==='three'?{...n,status:'queued',delivery:2,task:'续派核验'}:n),
  delivery:{root:'one',report_file:null,verdict:null},timeline:[
    {ts:1700000002,type:'worker_followup_requested',worker_id:'three',delivery:2,detail:'请补全缺少的说明'},
  ]}

test('折叠重复的退出码时保留额外诊断和原始事件文本',()=>{
  const detail='- 编译: FAIL(exit=2) · 缺少类型定义\n- 自测: FAIL(exit=1)'
  const event={type:'checks_result',passed:false,reason:'check_failed',detail}
  const checks=[{name:'编译',status:'fail',exit_code:2},{name:'自测',status:'fail',exit_code:1}]
  expect(eventDescription(event,checks)).toBe('未通过 · - 编译: FAIL(exit=2) · 缺少类型定义')
  expect(eventDescription(event)).toContain(detail)
})

test('实例按服务端回执列出每项检查、耗时和待补报告，不推断整体成功',async({page})=>{
  const h=await hostFixture(page,{api:({path})=>{
    if(path==='/runs/run-beta/graph')return {json:{...start,timeline:[
      {ts:1699999999,type:'checks_result',worker_id:'three',delivery:1,passed:false,
        reason:'receipt_unavailable',detail:'检查期间内容已变化'},
      {ts:1700000000,type:'checks_result',worker_id:'three',delivery:1,passed:false,
        reason:'check_failed',detail:'- 文件恢复: FAIL(exit=2)\n- 离线迁移: FAIL（离线迁移，缺少 tsconfig.json）',items:[
        {name:'消息同步',status:'pass',exit_code:0,elapsed_ms:528},
        {name:'文件恢复',status:'fail',exit_code:2,elapsed_ms:1450},
        {name:'离线迁移',status:'not_run',elapsed_ms:0,error:'离线迁移，缺少 tsconfig.json'},
      ]},
      {ts:1700000001,type:'report_pending',worker_id:'three',delivery:1,detail:'请附当前产物的校验结果'},
    ]}}
  }})
  await h.goto()
  const graph=page.locator('.live-graph:visible').first()
  await graph.locator('[data-instance="three"]').click()
  const detail=graph.locator('.live-details')
  await expect(detail).toContainText('报告待补')
  await expect(detail).toContainText('请附当前产物的校验结果')
  const batch=detail.locator('[data-event="checks_result"]').filter({hasText:'文件恢复'})
  await expect(batch).toContainText('未通过')
  await expect(batch).not.toContainText('FAIL(exit=2)')
  await expect(batch).not.toContainText('离线迁移，缺少')
  await expect(detail).toContainText('检查期间内容已变化')
  const list=detail.getByRole('list',{name:'检查明细'})
  await expect(list.getByRole('listitem')).toHaveCount(3)
  for(const field of ['消息同步','528 ms','文件恢复','退出码 2','1.45 s','离线迁移','未执行','缺少 tsconfig.json'])
    await expect(list).toContainText(field)
})
test('真实运行拓扑用实例 ID 关联递归派发与交付轮次，拒绝循环与重复实例',()=>{
  const old=projectGraph('old',start.nodes),current=projectGraph('new',next.nodes)
  expect(old.runId).toBe('old')
  expect(current.runId).toBe('new')
  expect(old.instances?.get('three')?.delivery).toBe(1)
  expect(current.instances?.get('three')?.delivery).toBe(2)
  expect([...current.tree!.ancestors('three')]).toEqual(['two','one'])
  expect([...current.tree!.labels.values()]).toEqual(['协调 01','协调 02','协调 03'])
  expect(projectGraph('duplicate',[nodes[0],nodes[0]]).error).toContain('重复')
  expect(projectGraph('bad',[{...nodes[0],parent:'three'},...nodes.slice(1)]).error).toContain('循环')
  expect([...projectGraph('missing',nodes.slice(1)).missing!]).toEqual(['two'])
})

test('时间线游标严格校验，不可把不同代记录拼接到一起，报告独立发布触发完整读取',()=>{
  const merged=mergeGraph(start,next)!
  expect(merged.nodes).toHaveLength(3)
  expect(merged.timeline).toHaveLength(3)
  expect(merged.delivery).toEqual(next.delivery)
  expect(mergeGraph(merged,next)).toBeUndefined()
  expect(mergeGraph(undefined,next)).toBeUndefined()
  const delta={unchanged:true,revision:merged.revision,finished:false,executor_status:'external',report_file:null}
  const changed=mergeGraph(merged,delta)!
  expect(changed.executor_status).toBe('external')
  expect(changed.timeline).toBe(merged.timeline)
  expect(mergeGraph(changed,delta)).toBe(changed)
  expect(mergeGraph(changed,{...delta,report_file:'report.md'})).toBeUndefined()
  const reset=mergeGraph(changed,{...start,revision:'b.1',timeline:[]})!
  expect(reset.timeline).toEqual([])
  expect(()=>mergeGraph(reset,{nodes:null})).toThrow(/实例列表/)
})

test('调度页按服务增量更新，暂停仍展示归档记录，续派不重复节点，异常后可刷新',async({page})=>{
  let phase=0
  const revisions:(string|null)[]=[]
  const h=await hostFixture(page,{api:({path,query})=>{
    if(path==='/runs/run-beta/workers/three/history'){
      expect(query.get('view')).toBe('task')
      expect(query.get('at')).toBe('1700000001')
      return {json:{delivery:1,task:'原始说明，含超出拓扑截断范围的文字。'}}
    }
    if(path!=='/runs/run-beta/graph')return
    expect(query.get('timeline')).toBe('1')
    const cursor=query.get('revision')
    revisions.push(cursor)
    if(phase===3)return {status:503,json:{error:'图服务暂不可用'}}
    if(phase===4)return {json:{...start,revision:'other.2',timeline:[]}}
    if(phase===0)return {json:cursor?{revision:start.revision,unchanged:true,executor_status:'running',finished:false}:start}
    if(cursor===start.revision)return {json:next}
    const executor_status=phase===2?'external':'paused'
    if(cursor===next.revision)return {json:{revision:next.revision,unchanged:true,executor_status,finished:false}}
    return {json:{...mergeGraph(start,next),executor_status}}
  }})
  await h.goto()
  const graph=page.locator('.live-graph:visible').first()
  await expect(graph).toHaveAttribute('data-run-id','run-beta')
  await expect(graph.locator('[data-instance]')).toHaveCount(3)
  const last=graph.locator('[data-instance="three"]')
  await expect(last).toHaveAttribute('data-parent','two')
  await expect(last).toHaveAttribute('data-worker-status','failed')
  await last.click()
  await expect(graph.locator('.live-details')).toContainText('内容尚不完整')
  phase=1
  await expect(graph).toHaveAttribute('data-executor','paused',{timeout:6500})
  await expect(graph.locator('[data-instance]')).toHaveCount(3)
  await expect(last).toHaveAttribute('data-delivery','2')
  await expect(graph.locator('.live-details')).toContainText('请补全缺少的说明')
  await expect(graph.locator('.live-details li')).toHaveCount(2)
  await graph.getByRole('button',{name:'交付轮次'}).click()
  await page.getByRole('menuitemradio',{name:'第 1 轮'}).click()
  await expect(graph.locator('.live-details li')).toHaveCount(1)
  await expect(graph.locator('.live-details li')).toContainText('内容尚不完整')
  await graph.getByRole('button',{name:'查看下发原文'}).click()
  await expect(graph.locator('.live-source')).toContainText('超出拓扑截断范围')
  await expect(graph.getByRole('button',{name:'替换 Worker'})).toHaveCount(0)
  phase=2
  await expect(graph).toHaveAttribute('data-executor','external',{timeout:6500})
  expect(revisions).toContain('version-a.3')
  expect(revisions).toContain('version-a.5')
  phase=3
  await expect(graph.getByRole('button',{name:'刷新运行拓扑'})).toHaveCount(0)
  await expect(graph.getByRole('alert')).toContainText('图服务暂不可用',{timeout:6500})
  await expect(last).toHaveAttribute('data-delivery','2')
  phase=4
  await graph.getByRole('button',{name:'重试读取'}).click()
  await expect(graph).toHaveAttribute('data-revision','other.2')
  await expect(graph.locator('.live-details li')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('请补全缺少的说明')
})

test('项目内窄屏运行图可定位深层实例，服务首次失败不加载静态样例',async({page})=>{
  let fail=true
  await page.setViewportSize({width:390,height:844})
  const h=await hostFixture(page,{api:({path})=>{
    if(path==='/runs/run-beta/graph')return fail?{status:503,json:{error:'工作区不可用'}}:{json:start}
  }})
  await h.goto('?page=graph&project=beta&session=session-c&run=run-beta')
  const graph=page.locator('.live-graph:visible').first()
  await expect(graph.getByRole('alert')).toContainText('工作区不可用')
  await expect(graph.locator('.vertex')).toHaveCount(0)
  fail=false
  await graph.getByRole('button',{name:'重试读取'}).click()
  await graph.getByRole('button',{name:'需求视角'}).click()
  await graph.getByRole('button',{name:'定位节点'}).click()
  await page.getByLabel('查找 Worker 或需求').fill('验证目录')
  await page.getByLabel('查找 Worker 或需求').press('Enter')
  await expect(graph.locator('.live-details')).toContainText('验证目录')
  await graph.getByRole('button',{name:'关闭运行详情'}).click()
  await expect(graph.locator('[data-instance="three"]')).toBeVisible()
  expect(await graph.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(h.unexpected).toEqual([])
})

test('真实模式自动观察无常驻刷新键，慢请求期间不重入，后台暂停并在可见时恢复',async({page})=>{
  await page.clock.install()
  let release!:()=>void
  const gate=new Promise<void>(resolve=>{release=resolve})
  let calls=0
  const h=await hostFixture(page,{api:async({path,query})=>{
    if(path!=='/runs/run-beta/graph')return
    calls++
    if(calls===2)await gate
    return {json:query.has('revision')?{revision:start.revision,unchanged:true,finished:false,executor_status:'paused'}:start}
  }})
  await h.goto('?page=graph&project=beta&session=session-c&run=run-beta')
  const graph=page.locator('.live-graph:visible').first()
  await expect(graph).toHaveAttribute('data-executor','running')
  await expect(graph.locator('.lucide-refresh-cw')).toHaveCount(0)
  await page.clock.fastForward(3200)
  await expect.poll(()=>calls).toBe(2)
  await page.clock.fastForward(12000)
  expect(calls).toBe(2)
  release()
  await expect(graph).toHaveAttribute('data-executor','paused')
  const visibility=(hidden:boolean)=>page.evaluate(hidden=>{
    Object.defineProperty(document,'hidden',{value:hidden,configurable:true})
    document.dispatchEvent(new Event('visibilitychange'))
  },hidden)
  await visibility(true)
  await page.clock.fastForward(15000)
  expect(calls).toBe(2)
  await visibility(false)
  await expect.poll(()=>calls).toBe(3)
  expect(h.unexpected).toEqual([])
})
