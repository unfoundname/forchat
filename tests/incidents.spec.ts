import { test, expect } from 'playwright/test'
import type { Run } from '../src/data/runs'
import { incidents } from '../src/dispatch/incidents'
import { dispatch } from '../src/session/execution'
import { applyCommand, retrySnapshot, scheduled } from '../src/session/runtime'
import { initialFlows, initialWorkers } from '../src/studio/seeds'

const tree='按需求拆分语音通话\n1. 通话面板\n   - 静音与挂断\n   - 切换音频设备\n2. 通话记录\n   - 保存时长\n   - 未接来电提醒'
const sample=(id:string,project='回声',now=1000)=>dispatch({id,project,now,requestId:id,sessionId:'room',
  flows:initialFlows,workers:initialWorkers,body:tree,filenames:[]})
const view=(run:Run,end=60000)=>scheduled([run],end)[0]

test('普通等待、排队和主动暂停不计异常，停止整轮只记录一次',()=>{
  const raw=sample('one')
  const pause=applyCommand(raw,raw,'pause',2000)
  const queue=scheduled([pause,sample('two','回声',2200)],4000)
  expect(incidents([raw,...queue])).toHaveLength(0)
  const stopped=view(applyCommand(pause,queue[1],'stop',5000))
  expect(stopped.workers.filter(w=>w.stopped).length).toBeGreaterThan(1)
  expect(incidents([stopped])).toMatchObject([{state:'stopped',kind:'run',at:5000}])
})

test('运行中停止的子实例被检查失败和主控转述后保持同一故障，关联正确路径、下游和原始时间',()=>{
  const raw=sample('one')
  const broken=applyCommand(raw,raw,'stop-worker',1500,raw.workers[1].id)
  const open=incidents([view(broken,1800)])
  expect(open).toMatchObject([{kind:'worker',state:'open',at:1500,affected:2,path:['语音通话','通话面板']}])
  const final=incidents([view(broken)])
  expect(final.map(i=>i.id)).toEqual(open.map(i=>i.id))
  expect(final[0].worker?.id).toBe(raw.workers[1].id)
  expect(final[0].keywords).toContain('通话面板')
})

test('停止后替换的历史不被抹掉，交付前为恢复中，完成后恢复；直接替换健康实例不报警',()=>{
  const raw=sample('one')
  const id=raw.workers[1].id
  const stopped=applyCommand(raw,raw,'stop-worker',1500,id)
  const replaced=applyCommand(stopped,view(stopped,2000),'replace-worker',2000,id)
  const repairing=incidents([view(replaced,2100)])
  expect(repairing).toMatchObject([{state:'recovering',at:1500}])
  expect(incidents([view(replaced)])).toMatchObject([{state:'resolved',id:repairing[0].id}])
  expect(incidents([view(applyCommand(raw,raw,'replace-worker',2000,id))])).toHaveLength(0)
})

test('多次重试只沿同项目同会话的重试关系找到最新结果，忽略新版本和人工修改',()=>{
  const raw=sample('one')
  const first=view(applyCommand(raw,raw,'stop-worker',1500,raw.workers[1].id))
  const retry=retrySnapshot(raw,61000,'two')
  const second=view(applyCommand(retry,retry,'stop-worker',62000,retry.workers[2].id),130000)
  const third=retrySnapshot(raw,132000,'three')
  third.retryOf='two'
  const replica={...second,project:'另一个项目',id:'unrelated',status:'done' as const,workers:[],events:[],checks:[],error:undefined}
  const revision={...sample('feedback'),baseRunId:'one',revisionOf:'one'}
  const entries=incidents([first,replica,second,revision])
  expect(entries.filter(i=>i.state==='open'&&!i.successor)).toHaveLength(1)
  expect(entries.find(i=>i.run===first)?.successor).toBe(second)
  expect(incidents([third,second,first]).map(i=>i.state)).toEqual(['recovering','recovering'])
  expect(incidents([second,first,view(third,200000)])).toMatchObject([
    {state:'resolved',successor:{id:'three'}},{state:'resolved',successor:{id:'three'}},
  ])
  expect(incidents([{...first,retriedBy:'three'},view({...third,retryOf:undefined},200000)])[0].state).toBe('resolved')
})

test('跨项目同名实例、多处并发错误可定位，静态错误、单独检查和未定位故障不丢失',()=>{
  const a=sample('a'),b=sample('b','其他项目')
  const worker={...a.workers[1],id:'same',state:'waiting' as const,error:'读写失败'}
  const first:Run={...a,submittedAt:undefined,workers:[a.workers[0],worker]}
  const second:Run={...b,workers:[b.workers[0],{...worker,parent:b.workers[0].id,error:'校验超时'}]}
  const check:Run={...sample('check'),status:'failed',checks:[{label:'文件核对',status:'fail',detail:'内容已变化',workerId:'check-w2'}]}
  const failed:Run={...sample('run'),status:'failed',error:'服务中断'}
  const result=incidents([first,second,check,failed])
  expect(new Set(result.map(i=>i.id)).size).toBe(4)
  expect(result.find(i=>i.run===second)?.detail).toBe('校验超时')
  expect(result.find(i=>i.run===check)).toMatchObject({kind:'check',worker:{id:'check-w2'}})
  expect(result.find(i=>i.run===failed)).toMatchObject({kind:'run',detail:'服务中断'})
})

test('并发 60 个项目、每个 41 个实例，同名节点按运行与实例归属，不误判兄弟节点或等待项',()=>{
  const base=sample('base')
  const batch=Array.from({length:60},(_,n):Run=>{
    const root={...base.workers[0],id:'root'}
    const children=Array.from({length:40},(_,i)=>({
      ...base.workers[1],id:'work-'+i,parent:i<20?'root':'work-'+(i-20),
      task:'检查布局',error:i===n%20?'检查中断':undefined,
    }))
    return {...base,id:'batch-'+n,projectId:'P-'+n,workers:[root,...children]}
  })
  const result=incidents(batch)
  expect(result).toHaveLength(60)
  expect(new Set(result.map(item=>item.id)).size).toBe(60)
  for(const issue of result){
    expect(issue.affected).toBe(1)
    expect(issue.worker?.error).toBe('检查中断')
    expect(issue.path).toEqual(['语音通话','检查布局'])
  }
})

test('同一实例替换后再停，历史轮次和当前待处理实例有不同标识',()=>{
  const raw=sample('one')
  const id=raw.workers[1].id
  const stopped=applyCommand(raw,raw,'stop-worker',1500,id)
  const old=incidents([view(stopped,1600)])[0]
  const replaced=applyCommand(stopped,view(stopped,2000),'replace-worker',2000,id)
  const again=applyCommand(replaced,view(replaced,2400),'stop-worker',2400,id)
  const [current,history]=incidents([view(again,2600)])
  expect(current.state).toBe('open')
  expect(current.at).toBe(2400)
  expect(history.id).toBe(old.id)
  expect(history.state).toBe('stopped')
  expect(current.id).not.toBe(history.id)
})
