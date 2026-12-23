import {test,expect} from 'playwright/test'
import {pathToFileURL} from 'node:url'
import type {Run} from '../src/data/runs'
import {applyCommand,checkCommandTarget,retrySnapshot,scheduled} from '../src/session/runtime'

function sample(id:string,project=id,submittedAt=1000):Run {
  return {id,project,submittedAt,title:'同名任务',workflow:'检查',workflowId:'check',status:'running',elapsed:0,
    workers:Array.from({length:41},(_,i)=>({
      id:'w'+i,parent:i?'w'+Math.floor((i-1)/5):undefined,glyph:'review' as const,
      name:'审查',task:'检查'+i,instruction:'按交付要求检查'+i,state:i?'waiting' as const:'running' as const,action:'等待',
    }))}
}

test('历史、停止、暂停及排队不因其他项目的计时刷新重建',()=>{
  const history=Array.from({length:240},(_,i)=>sample('old-'+i))
  const first=sample('paused')
  const paused=applyCommand(first,first,'pause',5000)
  const pending=sample('waiting',first.project,6000)
  const another=sample('stopped')
  const stopped=applyCommand(another,another,'stop',9000)
  const current=sample('live','live',50000)
  const batch=[...history,paused,pending,stopped,current]
  const start=scheduled(batch,52000)
  const tick=scheduled(batch,53000)
  expect(tick[0].elapsed-start[0].elapsed).toBe(1)
  expect(tick[0]).not.toBe(start[0])
  expect(tick.filter((r,i)=>r===start[i])).toHaveLength(243)
  expect(tick.slice(1).every((run,i)=>run.workers===start[i+1].workers&&run.events===start[i+1].events)).toBe(true)
})

test('暂停累计时间和前序运行改变时，后续任务的顺序、开工时间和交付时间重新计算',()=>{
  const head=sample('head','project',1000)
  const second=sample('second','project',2000)
  const third=sample('third','project',3000)
  const paused=applyCommand(head,head,'pause',6000)
  const [last,waiting,held]=scheduled([paused,second,third],50000)
  expect(last).toMatchObject({status:'queued',position:2,queuedBehind:'head'})
  expect(held).toMatchObject({status:'paused',elapsed:5})
  const cancel=applyCommand(second,waiting,'stop',55000)
  const [moved,cancelled]=scheduled([paused,cancel,third],58000)
  expect(moved).toMatchObject({status:'queued',position:1,queuedBehind:'head'})
  expect(cancelled).toMatchObject({status:'stopped',startedAt:undefined,elapsed:0})
  const resumed=applyCommand(paused,held,'resume',60000)
  const [running,same,done]=scheduled([resumed,cancel,third],100000)
  expect(done.endedAt).toBe(96000)
  expect(same).toBe(cancelled)
  expect(running).toMatchObject({status:'running',startedAt:96000,elapsed:4})
  const [delivery]=scheduled([resumed,cancel,third],160000)
  expect(delivery.deliveredAt).toBe(137000)
  const [reordered]=scheduled([head,second,third],160000)
  expect(reordered.deliveredAt).toBe(124000)
  const [earlier]=scheduled([head,second,third],52000)
  expect(earlier).toMatchObject({status:'queued',queuedBehind:'second',position:1})
  expect(earlier.deliveredAt).toBeUndefined()
})

test('替换或重试保留原轮，不同来源的同名记录不共用投影',()=>{
  const head=sample('origin')
  const fail=applyCommand(head,head,'stop-worker',2000,'w1')
  const [failed]=scheduled([fail],50000)
  const retry=retrySnapshot(fail,51000,'second')
  const [next,original]=scheduled([fail,retry],54000)
  expect(original).toBe(failed)
  expect(original.status).toBe('failed')
  expect(next).toMatchObject({status:'running',retryOf:'origin',elapsed:3})
  expect(scheduled([head],54000)[0].status).toBe('review')
  expect(scheduled([fail],54000)[0]).toBe(failed)
  const replacement=applyCommand(fail,fail,'replace-worker',3000,'w1')
  expect(scheduled([replacement],54000)[0].status).toBe('review')
  expect(failed.workers[1].stopped).toBe(true)
})

test('命令拒绝过期的排队撤回、已交付运行及同名但已被替换的实例',()=>{
  const first=sample('one','project')
  const next=sample('two','project',2400)
  const [waiting]=scheduled([first,next],41999)
  const [started]=scheduled([first,next],42000)
  expect(()=>checkCommandTarget(waiting,started)).toThrow('已开始执行')
  expect(()=>checkCommandTarget(started,scheduled([first,next],96000)[0])).toThrow('等待验收')
  const stopped=applyCommand(next,started,'stop-worker',42500,'w1')
  const [paused]=scheduled([first,stopped],43000)
  expect(()=>checkCommandTarget(started,paused,'w1')).toThrow('已停止或被替换')
  expect(()=>checkCommandTarget(started,paused,'w2')).not.toThrow()
  const replaced=applyCommand(stopped,paused,'replace-worker',43500,'w1')
  expect(()=>checkCommandTarget(started,scheduled([first,replaced],44000)[0],'w1')).toThrow('已停止或被替换')
})

test('保存消息时复用已读记录，其他窗口在同步事件前的新写入也能被合并',async({page})=>{
  const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
  await page.goto(base+'#session/voice')
  const send=async(text:string)=>{
    await page.getByRole('textbox',{name:'会话输入框'}).fill(text)
    await page.getByRole('button',{name:'发送需求',exact:true}).click()
  }
  await send('你好')
  await page.evaluate(()=>{
    const original=JSON.parse
    const saved=localStorage.getItem('workbench.v1.feedback')
    const stats={reads:0}
    Object.assign(window,{stats})
    JSON.parse=(s,fn)=>{
      if(s===saved)stats.reads++
      return original(s,fn)
    }
  })
  await send('现在进度怎么样？')
  expect(await page.evaluate(()=>(window as unknown as {stats:{reads:number}}).stats.reads)).toBe(0)
  // The sender has not seen a storage event yet; the next edit must reread the changed text.
  await page.evaluate(()=>{
    const key='workbench.v1.feedback'
    const data=JSON.parse(localStorage.getItem(key)!)
    data.voice.push({id:'other',body:'另一个窗口的消息',answer:'已记录'})
    localStorage.setItem(key,JSON.stringify(data))
  })
  await send('在吗')
  await expect(page.locator('.turn')).toHaveCount(4)
  await expect(page.locator('.turn').nth(2)).toContainText('另一个窗口的消息')
  await page.reload()
  await expect(page.locator('.turn')).toHaveCount(4)
})
