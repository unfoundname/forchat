import { test,expect,type Page } from 'playwright/test'
import { hostFixture } from './helpers/hostFixture'
import { available,command,receipt,submitCommand,type Target } from '../src/forchat/graph/commandProtocol'

const run:Target={
  projectId:'beta',run:{id:'run-beta',status:'running'},executor:'running',finished:false,
  worker:{id:'w-1',parent:'w-0',delivery:2,name:'开发',task:'截断的概要',status:'running'},
}
const ended:Target={...run,run:{...run.run,status:'failed',raw:{canRetry:true}},executor:'finished',finished:true}

test('暂停、恢复、停止与原任务重试的操作边界按服务端状态区分',()=>{
  expect(command(run,'pause','')).toEqual({path:'/runs/run-beta/pause'})
  expect(command({...run,executor:'paused'},'resume','')).toEqual({path:'/runs/run-beta/resume'})
  expect(command(run,'stop','')).toEqual({path:'/runs/run-beta/stop'})
  expect(command(ended,'retry','test-id-2026')).toEqual({
    path:'/projects/beta/runs/run-beta/retry',payload:{requestId:'test-id-2026'},
  })
  expect(receipt(ended,'retry',202,{id:'run-2',retry_of:'run-beta'}).retryId).toBe('run-2')
  expect(()=>receipt(ended,'retry',202,{id:'run-2',retry_of:'another'})).toThrow()
  expect(available({...ended,run:{...ended.run,raw:{canRetry:false}}},'retry')).toBe(false)
  expect(available({...ended,executor:'running',finished:false},'retry')).toBe(false)
  expect(available(ended,'resume')).toBe(false)
  expect(available({...run,executor:'external'},'stop')).toBe(false)
})

test('主控消息必须有排队回执，选中子实例也不改变主控接收目标',()=>{
  expect(command(run,'message','  大厅背景灰一点  ')).toEqual({
    path:'/runs/run-beta/message',payload:{text:'大厅背景灰一点'},
  })
  const ack={run_id:'run-beta',worker_id:'w-0',queued:true}
  expect(receipt(run,'message',202,ack).note).toContain('排入主控队列')
  expect(()=>receipt(run,'message',200,ack)).toThrow()
  expect(()=>receipt(run,'message',202,{...ack,queued:false})).toThrow()
  expect(()=>receipt(run,'message',202,{...ack,run_id:'run-alpha'})).toThrow()
})

test('实例替换必须返回新实例编号，不把概要当作原文回传、不假造交付轮次',()=>{
  expect(command(run,'replace','')).toEqual({path:'/runs/run-beta/workers/w-1/replace'})
  expect(command(run,'stopWorker','')).toEqual({path:'/runs/run-beta/workers/w-1/stop'})
  expect(receipt(run,'replace',200,{old:'w-1',new:'w-2'}).replacement).toEqual({old:'w-1',next:'w-2'})
  expect(()=>receipt(run,'replace',200,{old:'w-1',new:'w-1'})).toThrow()
  expect(()=>receipt(run,'replace',200,{old:'w-5',new:'w-2'})).toThrow()
  expect(available({...run,worker:{...run.worker!,status:'done'}},'replace')).toBe(false)
  expect(available({...run,worker:{...run.worker!,parent:null}},'stopWorker')).toBe(false)
})

test('检查与提交间的失效目标防护，已结束的暂停任务不发送 resume，续派后的实例不发送 stop',async()=>{
  const location=Object.getOwnPropertyDescriptor(globalThis,'location')
  const fetch=globalThis.fetch
  const calls:string[]=[]
  try{
    Object.defineProperty(globalThis,'location',{value:{origin:'https://fixture.invalid'},configurable:true})
    let response={executor_status:'finished',finished:true,nodes:[{...run.worker,delivery:3}]}
    globalThis.fetch=async(url,init)=>{
      calls.push((init?.method||'GET')+' '+String(url))
      return Response.json(response)
    }
    await expect(submitCommand({...run,executor:'paused'},'resume','')).rejects.toThrow('运行状态已经变化')
    response={...response,executor_status:'running',finished:false}
    await expect(submitCommand(run,'stopWorker','')).rejects.toThrow('实例或交付轮次已变化')
    expect(calls).toEqual(Array(2).fill('GET https://fixture.invalid/runs/run-beta/graph?timeline=1'))
  }finally{
    if(location)Object.defineProperty(globalThis,'location',location)
    else Reflect.deleteProperty(globalThis,'location')
    globalThis.fetch=fetch
  }
})

const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const scene='?project=beta&session=session-c&run=run-beta'
const graphPath='/runs/run-beta/graph'
function snapshot(executor='running',extra:Record<string,unknown>[]=[]){
  return {executor_status:executor,finished:executor==='finished',revision:'fixture.'+extra.length,nodes:[
    {id:'root',name:'项目主控',parent:null,template:'root',status:executor==='finished'?'failed':'running',delivery:1,task:'整理山谷资料'},
    ...extra,
  ],timeline:[],delivery:{root:'root',files:[],checks:[],handoffs:[]}}
}

test('同源模式向主控追加，回执仅说明排队，暂停恢复依据服务端图',async({page})=>{
  let executor='running'
  const fixture=await hostFixture(page,{api:({path,method})=>{
    if(method==='GET'&&path===graphPath)return {json:snapshot(executor)}
    if(method!=='POST')return
    if(path==='/runs/run-beta/message')return {json:{run_id:'run-beta',worker_id:'root',queued:true},status:202}
    if(path==='/runs/run-beta/pause'){executor='paused';return {json:{id:'run-beta',pause:true}}}
    if(path==='/runs/run-beta/resume'){executor='running';return {json:{id:'run-beta',resume:true}}}
    if(path==='/runs/run-beta/stop'){executor='cancelled';return {json:{id:'run-beta',stopped_workers:1}}}
  }})
  await fixture.goto(scene)
  await button(page,'追加指令').click()
  const text=page.getByRole('textbox',{name:'补充指令'})
  await text.fill('请先核对末尾两条。')
  await text.press('Control+Enter')
  await expect(page.locator('.fc-run-feedback')).toContainText('排入主控队列')
  await button(page,'暂停运行').click()
  await button(page,'恢复运行').click()
  await button(page,'停止运行').click()
  await expect(page.locator('.live-graph')).toHaveAttribute('data-executor','cancelled')
  const sent=fixture.requests.filter(r=>r.method==='POST')
  expect(sent.map(r=>r.path)).toEqual(['message','pause','resume','stop'].map(k=>'/runs/run-beta/'+k))
  expect(sent[0].body).toEqual({text:'请先核对末尾两条。'})
  expect(fixture.unexpected).toEqual([])
})

test('选中子实例替换及停止，严格按新编号请求，拒绝时显示原因并保留服务器状态',async({page})=>{
  const worker={id:'w-1',parent:'root',template:'developer',task:'整理文档',name:'开发',delivery:2,status:'running'}
  let replaced=false
  const fixture=await hostFixture(page,{api:({path,method})=>{
    if(method==='GET'&&path===graphPath)return {json:snapshot('running',replaced?
      [{...worker,status:'killed'},{...worker,id:'w-2',delivery:1}]:[worker])}
    if(method==='POST'&&path==='/runs/run-beta/workers/w-1/replace'){
      replaced=true
      return {json:{old:'w-1',new:'w-2'}}
    }
    if(method==='POST'&&path==='/runs/run-beta/workers/w-2/stop')
      return {status:409,json:{error:'无法停止，状态已变更'}}
  }})
  await fixture.goto(scene)
  await page.locator('[data-instance="w-1"]').click()
  await button(page,'替换 Worker').click()
  const fresh=page.locator('[data-instance="w-2"]')
  await expect(fresh).toHaveAttribute('aria-pressed','true')
  await expect(fresh).toHaveAttribute('data-delivery','1')
  await expect(page.locator('[data-instance="w-1"]')).toHaveAttribute('data-worker-status','killed')
  await button(page,'停止实例').click()
  await expect(page.locator('.fc-run-feedback')).toContainText('无法停止，状态已变更')
  await expect(fresh).toHaveAttribute('data-worker-status','running')
  expect(fixture.unexpected).toEqual([])
})

test('只允许可重试的历史任务使用独立入口，网络失败后复用重试 requestId',async({page})=>{
  const path='/projects/beta/runs/run-beta/retry'
  let tries=0
  const fixture=await hostFixture(page,{api:r=>{
    if(r.method==='GET'&&r.path===graphPath)return {json:snapshot('finished')}
    if(r.method==='POST'&&r.path===path) {
      if(++tries===1)return {status:503,json:{error:'暂时无法重试'}}
      const previous=fixture.runs[0]
      previous.canRetry=false
      const retry={...previous,id:'run-retry',retryOf:previous.id,status:'running',title:'重新归档山谷资料'}
      fixture.runs.unshift(retry)
      fixture.sessions.find(s=>s.id===retry.sessionId)!.runIds.push(retry.id)
      return {status:202,json:{id:retry.id,retry_of:previous.id}}
    }
  }})
  fixture.runs[0].status='failed'
  fixture.runs[0].canRetry=true
  await fixture.goto(scene)
  await expect(button(page,'恢复运行')).toHaveCount(0)
  await button(page,'重试原任务').click()
  await expect(page.locator('.fc-run-feedback')).toContainText('暂时无法重试')
  await button(page,'重试原任务').click()
  await expect.poll(()=>fixture.requests.filter(r=>r.method==='POST').length).toBe(2)
  const submitted=fixture.requests.filter(r=>r.method==='POST')
  expect(submitted.map(r=>r.path)).toEqual([path,path])
  expect(submitted[0].body.requestId).toMatch(/^[a-z0-9][a-z0-9-]{7,47}$/)
  expect(submitted[1].body).toEqual(submitted[0].body)
  await expect(page.locator('.live-graph:visible')).toHaveAttribute('data-run-id','run-retry')
  await button(page,'原任务').click()
  await expect(page.locator('.live-graph:visible')).toHaveAttribute('data-run-id','run-beta')
  await expect(button(page,'重试原任务')).toHaveCount(0)
  await expect(button(page,'重试记录')).toBeVisible()
  expect(fixture.unexpected).toEqual([])
})

test('余额中断只恢复服务端给出的快照，不能把普通失败或旧快照变成新任务',async()=>{
  const target:Target={...ended,run:{...ended.run,raw:{canResume:true,outcome:'balance_required',balanceCheckpoint:17.5}}}
  expect(command(target,'resume','')).toEqual({
    path:'/runs/run-beta/resume',payload:{expectedState:'balance_required',balanceCheckpoint:17.5}
  })
  expect(available({...target,run:{...ended.run,raw:{canResume:true}}},'resume')).toBe(false)
  const location=Object.getOwnPropertyDescriptor(globalThis,'location')
  const fetch=globalThis.fetch
  const calls:string[]=[]
  try{
    Object.defineProperty(globalThis,'location',{value:{origin:'https://fixture.invalid'},configurable:true})
    globalThis.fetch=async(url,init)=>{
      calls.push(init?.method||'GET')
      return Response.json({...snapshot('finished'), balanceCheckpoint:21})
    }
    await expect(submitCommand(target,'resume','')).rejects.toThrow('运行状态已经变化')
    expect(calls).toEqual(['GET'])
  }finally{
    if(location)Object.defineProperty(globalThis,'location',location)
    else Reflect.deleteProperty(globalThis,'location')
    globalThis.fetch=fetch
  }
})
