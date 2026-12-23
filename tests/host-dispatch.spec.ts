import {test,expect,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'
import {inventory} from '../src/forchat/inventory'
import {dispatchRows,filterRows} from '../src/forchat/dashboard/rows'

const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const source={sessionId:'session-a',messageId:'m-000000000001'}
const alpha={id:'run-alpha',title:'检查首页',task:'核对标题',sessionId:'session-b',taskSource:source,
  workflowId:'heavy',status:'done',canRetry:false,order:12,startedAt:12}

test('调度按项目和运行共同定位，区分任务来源、归档会话及未验收的已完成记录',()=>{
  const group=(id:string)=>({
    id,name:'项目'+id,sessions:[{id:'session-b',title:'运行记录'},{id:'session-a',title:'发起会话',archived:id==='b'}],
    runs:[{...alpha,status:id==='a'?'done':'interrupted'}, {id:'other',status:'unknown'}],
  })
  const rows=dispatchRows(inventory({projects:[group('a'),group('b'),{...group('c'),archived:true}]},
    {projects:[]},{templates:[]}))
  expect(rows).toHaveLength(4)
  expect(new Set(rows.map(r=>r.key)).size).toBe(4)
  const owned=filterRows(rows,'a','发起会话 检查首页 heavy','finished')
  expect(owned.items).toHaveLength(1)
  expect(owned.items[0]).toMatchObject({status:'已完成',archive:{id:'session-b'},source:{id:'session-a'}})
  expect(owned.items[0].status).not.toContain('已验收')
  expect(filterRows(rows,'b','run-alpha','issues').items[0].source).toBeUndefined()
  expect(filterRows(rows,'','','all').counts).toEqual({active:0,issues:1,review:0,finished:1,all:4})
})

test('真实调度从筛选后的任务直达来源，另一条操作可独立打开运行归档会话',async({page})=>{
  const h=await hostFixture(page)
  h.runs.push({...alpha})
  h.sessions[1].runIds.push(alpha.id)
  await h.goto()
  const rows=page.locator('.fc-dispatch-list .run-button')
  await expect(rows).toHaveCount(2)
  await expect(rows.first()).toContainText('整理山谷资料')
  await button(page,'搜索运行任务').click()
  const query=page.getByRole('searchbox',{name:'查找运行'})
  await query.fill('星港 核对标题')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('已完成')
  await expect(rows.first()).not.toContainText('已验收')
  await query.click({button:'right'})
  await expect(page.getByRole('menu')).toHaveCount(0)
  await rows.first().click({button:'right'})
  await page.getByRole('menuitem',{name:'打开来源会话',exact:true}).click()
  await expect.poll(()=>new URL(page.url()).searchParams.get('session')).toBe('session-a')
  await expect.poll(()=>new URL(page.url()).searchParams.get('run')).toBe('run-alpha')
  await expect.poll(()=>h.requests.some(r=>r.path==='/sessions/session-a/messages')).toBe(true)
  await h.goto()
  await page.locator('.run-line[data-run-id="run-alpha"] .run-button').click({button:'right'})
  await page.getByRole('menuitem',{name:'打开运行归档会话',exact:true}).click()
  await expect.poll(()=>new URL(page.url()).searchParams.get('session')).toBe('session-b')
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('项目、异常与只看列表组合过滤，长表按页选择，窄屏没有水平溢出',async({page})=>{
  const h=await hostFixture(page)
  for(let i=0;i<90;i++)h.runs.push({...alpha,id:'verify-'+i,title:'回归核对 '+i,status:'failed',order:1000+i})
  await h.goto()
  await button(page,'调整工作区').click()
  await page.getByRole('menuitemradio',{name:'仅显示列表'}).click()
  const list=page.getByRole('region',{name:'任务列表'})
  await list.getByRole('button',{name:/^异常/}).click()
  await button(page,'按项目筛选').click()
  await page.getByRole('menuitemradio',{name:'星港项目'}).click()
  await expect(list.locator('.run-button')).toHaveCount(80)
  await button(page,'下一页运行').click()
  await expect(list.locator('.run-button')).toHaveCount(10)
  await expect(list.locator('.run-button').first()).toContainText('回归核对 9')
  for(const width of [1280,390,320]){
    await page.setViewportSize({width,height:720})
    for(const selector of ['.run-toolbar','.run-items','.run-grid']){
      expect(await list.locator(selector).first().evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
    }
  }
  await list.locator('.run-button').first().click()
  await expect(page.locator('.live-graph')).toHaveAttribute('data-run-id','verify-9')
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('暂停观察只冻结当前页的列表和图，不下发暂停命令，恢复显示最新工作区',async({page})=>{
  const h=await hostFixture(page)
  await h.goto()
  const graph=page.locator('.live-graph:visible')
  await expect(graph.locator('[data-instance]')).toHaveCount(1)
  await expect(button(page,'暂停运行')).toBeEnabled()
  await button(page,'暂停观察').click()
  await expect(button(page,'恢复观察')).toBeVisible()
  await expect(graph.locator('[data-instance]')).toHaveCount(1)
  await expect(button(page,'暂停运行')).toBeDisabled()
  await expect(button(page,'刷新全局调度')).toHaveCount(0)
  const polls=()=>h.requests.filter(r=>r.path==='/workspace').length
  const before=polls()
  h.runs[0].task='更新后的主控动态'
  await expect.poll(polls,{timeout:9000}).toBeGreaterThan(before)
  const list=page.locator('.fc-dispatch-list')
  await expect(list).not.toContainText('更新后的主控动态')
  await button(page,'恢复观察').click()
  await expect(list).toContainText('更新后的主控动态')
  await expect(button(page,'暂停运行')).toBeEnabled()
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})
