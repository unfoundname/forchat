import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const section=(p:Page)=>p.getByRole('region',{name:'Git 历史',exact:true})
const url='/projects/alpha/git-history'
const route='?project=alpha&page=git'
const first={id:'a'.repeat(40),parents:['b'.repeat(40)],title:'合并通知调整',author:'阿波',createdAt:1797150000,refs:['main'],runIds:['run-alpha']}
const older={id:'b'.repeat(40),parents:[],title:'初始化布局',author:'李青',createdAt:1797112345,refs:[],runIds:[]}
const branch='feature/消息+标题'
const pageOne={available:true,defaultRef:'main',refs:[{name:'main',commit:first.id},{name:branch,commit:older.id}],commits:[first],hasMore:true}
const pageTwo={...pageOne,commits:[older],hasMore:false}

test('项目 Git 只读按游标取更早记录，展开详情不带分支参数，显式来源跳回请求会话',async({page})=>{
  const h=await hostFixture(page,{api:req=>{
    if(req.path!==url||req.method!=='GET')return
    if(req.query.has('commit'))return {json:{commit:first,changes:[{path:'src/通知/index.ts',status:'M'}],total:220,hasMore:true}}
    return {json:req.query.get('offset')==='1'?pageTwo:pageOne}
  }})
  h.runs.push({...h.runs[0],id:'run-alpha',sessionId:'session-a',title:'排列通知栏',taskSource:{sessionId:'session-b',messageId:'m-000000000003'}})
  await h.goto(route)
  const git=section(page)
  await expect(git).toContainText(first.title)
  await button(page,'加载更早的提交').click()
  await expect(git).toContainText(older.title)
  const query=git.getByLabel('搜索已加载的提交')
  await query.fill('李青 bbb')
  await expect(git).not.toContainText(first.title)
  await expect(git).toContainText(older.title)
  await button(page,'清除提交搜索').click()
  await git.getByText(first.title,{exact:true}).click()
  await expect(git).toContainText('src/通知/index.ts')
  await expect(git).toContainText('仅显示前 1 项')
  await expect(git).toContainText('排列通知栏')
  await page.screenshot({path:test.info().outputPath('git-history.png')})
  const details=h.requests.find(r=>r.path===url&&r.query.has('commit'))
  expect(details?.query.toString()).toBe('commit='+first.id)
  await git.getByText('来源会话',{exact:true}).click()
  await expect(page.locator('.thread:visible')).toContainText('星港通知只展示一次。')
  await expect(git).toContainText('src/通知/index.ts')
  expect(h.requests.some(r=>r.method!=='GET')).toBe(false)
  expect(h.unexpected).toEqual([])
})


test('指定运行的提交和文件差异始终携带运行归属，脚本按文本显示',async({page})=>{
  const file='src/通知 [A+B].ts'
  const h=await hostFixture(page,{api:req=>{
    if(req.path==='/workspace')return {json:{...h.workspace(),capabilities:{gitPatch:true}}}
    if(req.path!==url)return
    if(!req.query.has('commit'))return {json:{...pageOne,hasMore:false}}
    if(!req.query.has('file'))return {json:{commit:first,changes:[{status:'M',path:file}],total:1,hasMore:false}}
    return {json:{commit:first.id,path:file,patch:'@@ -1 +1 @@\n-旧文案\n+<script id="marker">new</script>\n'}}
  }})
  h.runs.push({...h.runs[0],id:'run-alpha',sessionId:'session-a',title:'排列通知栏'})
  await h.goto(route)
  const git=section(page)
  await button(page,'按运行查看提交').click()
  await page.getByRole('menuitemradio',{name:/排列通知栏/}).click()
  await git.getByText(first.title,{exact:true}).click()
  await git.getByText(file,{exact:true}).click()
  await expect(git.locator('pre')).toContainText('+<script id="marker">new</script>')
  await expect(page.locator('#marker')).toHaveCount(0)
  const details=h.requests.filter(r=>r.path===url&&r.query.has('commit'))
  expect(details.length).toBe(2)
  expect(details.every(r=>r.query.get('runId')==='run-alpha'&&r.query.get('commit')===first.id)).toBe(true)
  expect(details[1].query.get('file')).toBe(file)
  await git.getByText(file,{exact:true}).click()
  await expect(git.locator('pre')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
})

test('窄屏切换分支与限定运行互斥，跨项目运行不会出现跳转入口',async({page})=>{
  await page.setViewportSize({width:340,height:740})
  const h=await hostFixture(page,{api:req=>{
    if(req.path!==url||req.method!=='GET')return
    if(req.query.has('commit'))return {json:{commit:first,changes:[],total:0,hasMore:false}}
    if(req.query.has('ref')||req.query.has('runId'))return {json:pageTwo}
    return {json:{...pageOne,commits:[{...first,runIds:['run-beta']}]}}
  }})
  h.runs.push({...h.runs[0],id:'run-alpha',sessionId:'session-a',title:'整理工作台'})
  await h.goto(route)
  const git=section(page)
  await git.getByText(first.title,{exact:true}).click()
  await expect(git).toContainText('关联运行')
  await expect(git.getByRole('button',{name:'来源会话'})).toHaveCount(0)
  await page.screenshot({path:test.info().outputPath('git-history-narrow.png')})
  await button(page,'选择 Git 分支').click()
  await page.getByRole('menuitemradio',{name:branch,exact:true}).click()
  await expect(git).toContainText(older.title)
  const last=()=>h.requests.filter(r=>r.path===url).at(-1)?.query
  expect(last()?.get('ref')).toBe(branch)
  await button(page,'按运行查看提交').click()
  await page.getByRole('menuitemradio',{name:/整理工作台/}).click()
  await expect.poll(()=>last()?.get('runId')).toBe('run-alpha')
  expect(last()?.has('ref')).toBe(false)
  await button(page,'选择 Git 分支').click()
  await page.getByRole('menuitemradio',{name:'所有分支'}).click()
  await expect.poll(()=>last()?.get('allBranches')).toBe('1')
  expect(last()?.has('runId')).toBe(false)
  await expect(git).toContainText(first.title)
  expect(await git.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(h.requests.some(r=>r.method!=='GET')).toBe(false)
  expect(h.unexpected).toEqual([])
})

test('仓库不可读时展示错误并允许重试，无仓库与无提交分开呈现',async({page})=>{
  await page.clock.install()
  let calls=0
  const h=await hostFixture(page,{api:req=>{
    if(req.path!==url||req.method!=='GET')return
    if(!calls++)return {status:503,json:{error:'仓库读取超时'}}
    return {json:{available:calls>2,defaultRef:null,refs:[],commits:[],hasMore:false}}
  }})
  await h.goto(route)
  await expect(section(page).getByRole('alert')).toContainText('仓库读取超时')
  await button(page,'重试读取').click()
  await expect(section(page)).toContainText('没有可读取的 Git 仓库')
  await expect(button(page,'刷新 Git 历史')).toHaveCount(0)
  await page.clock.fastForward(10000)
  await expect(section(page)).toContainText('暂无提交')
  expect(h.requests.some(r=>r.method!=='GET')).toBe(false)
  expect(h.unexpected).toEqual([])
})

test('Git 历史可见时自动同步，不丢已读分页与视口位置，收起后暂停',async({page})=>{
  await page.clock.install()
  const rows=Array.from({length:45},(_,i)=>({...first,id:String(i).padStart(40,'0'),title:'提交 '+i}))
  let calls=0
  const h=await hostFixture(page,{api:req=>{
    if(req.path!==url||req.method!=='GET')return
    calls++
    const offset=Number(req.query.get('offset'))
    return {json:{...pageOne,commits:rows.slice(offset,offset+40),hasMore:offset===0}}
  }})
  await h.goto(route)
  await button(page,'加载更早的提交').click()
  const list=section(page).locator('[data-scroll]')
  await expect(section(page).locator('.hg-entry')).toHaveCount(45)
  await expect.poll(()=>calls).toBeGreaterThanOrEqual(3)
  const anchor=section(page).getByText('提交 40',{exact:true})
  await anchor.evaluate(el=>el.scrollIntoView({block:'center'}))
  const y=()=>anchor.evaluate(el=>el.getBoundingClientRect().top)
  const before=await y()
  rows.unshift({...first,title:'新加入的提交'})
  await page.clock.fastForward(9000)
  await expect(section(page).locator('.hg-entry')).toHaveCount(46)
  await expect(list).toContainText('新加入的提交')
  await expect.poll(async()=>Math.abs(await y()-before)).toBeLessThan(2)
  await button(page,'收起预览区').click()
  await expect(section(page)).toHaveCount(0)
  const paused=calls
  await page.clock.fastForward(18000)
  expect(calls).toBe(paused)
  await button(page,'展开项目工作区').click()
  await expect.poll(()=>calls).toBeGreaterThan(paused)
  expect(h.requests.some(r=>r.method!=='GET')).toBe(false)
  expect(h.unexpected).toEqual([])
})
