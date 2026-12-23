import {test,expect} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

test('共享任务板按服务端认领更新，显示依赖、唤醒和后台命令，可定位 Worker',async({page})=>{
  let owned=false
  const h=await hostFixture(page,{api:({path})=>{
    if(path!=='/runs/run-beta/graph')return
    return {json:{revision:owned?'board.9':'board.6',executor_status:'running',finished:false,
      nodes:[{id:'w1',template:'root',workId:'root',name:'主控',status:'running',delivery:1,parent:null,
              lastWake:{at:120,reason:'job',elapsed:2.5}},
        {id:'w2',template:'work',workId:owned?'root/view':undefined,name:'资料负责人',delivery:1,
         task:'核对资料',parent:'w1',status:'running'}],
      timeline:[],board:[{workId:'root/view',parent:'w1',owner:owned?'w2':null,state:owned?'claimed':'ready',
         title:'核对资料与实际来源，验证不同目录的引用和资料来源在重新打开项目之后能否一一对应。'.repeat(4),targets:['读回资料'],revision:owned?2:1,after:[],writeScopes:['docs/readme']},
        {workId:'root/publish',parent:'w1',owner:null,state:'blocked',title:'发布文档',after:['root/view'],revision:1}],
      backgroundJobs:[{id:'job-a',state:'failed',workerId:'w2',command:'npm test',exitCode:3,elapsed:5}],
    }}
  }})
  await h.goto('?page=graph&project=beta&session=session-c&run=run-beta')
  const graph=page.locator('.live-graph:visible').first()
  await graph.getByRole('button',{name:'共享任务板'}).click()
  const board=graph.getByRole('region',{name:'共享任务板'})
  await expect(board).toContainText('待认领')
  await expect(board).toContainText('等待合入')
  await expect(board).toContainText('root/view')
  await expect(board).toContainText('后台命令完成')
  await expect(board).toContainText('退出码 3')
  owned=true
  const item=board.locator('[data-work-id="root/view"]')
  await expect(item).toContainText('已认领',{timeout:8000})
  const title=item.locator('button[aria-expanded] span')
  expect(await title.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThan(2)
  expect(await title.evaluate(el=>el.clientHeight)).toBeGreaterThan(30)
  await item.getByRole('button',{name:'查看任务范围'}).click()
  await expect(item).toContainText('docs/readme')
  await expect(item).toContainText('读回资料')
  await item.getByRole('button',{name:'定位 w2'}).click()
  await expect(graph.locator('.live-details')).toContainText('资料负责人')
  await page.setViewportSize({width:620,height:720})
  await graph.getByRole('button',{name:'共享任务板'}).click()
  await expect(board).toBeVisible()
  expect(await board.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThan(2)
  await graph.getByRole('button',{name:'返回拓扑'}).click()
  await expect(board).toHaveCount(0)
})
