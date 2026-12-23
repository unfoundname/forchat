import {test,expect,type Page} from 'playwright/test'
import {hostFixture,type MockRequest} from './helpers/hostFixture'

const route='?project=alpha&session=session-a'
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const field=(p:Page)=>p.getByRole('textbox',{name:'会话输入框',exact:true})
const apiCalls=(requests:MockRequest[],end:string)=>requests.filter(r=>r.method==='POST'&&r.path.endsWith(end))
async function send(page:Page,text:string) {
  await expect(field(page)).toBeEditable()
  await field(page).fill(text)
  await button(page,'发送需求').click()
}
const files=[{name:'检查.txt',mimeType:'text/plain',buffer:Buffer.from('只传这一份测试说明')}]

test('先保存消息和原件，再从服务器回执整理、启动并打开真实运行；归档会话不替代来源',async({page})=>{
  const h=await hostFixture(page)
  await h.goto(route)
  await expect(page.locator('.thread')).toContainText('已收到星港首页的要求。')
  await page.getByLabel('选择附件',{exact:true}).setInputFiles(files)
  await send(page,'检查窄屏标题是否被导航遮挡')
  await expect.poll(()=>h.requests.some(r=>r.path==='/runs/run-started/graph')).toBeTruthy()
  expect(h.requests.filter(r=>r.method==='POST').map(r=>r.path)).toEqual([
    '/sessions/session-a/messages','/projects/alpha/task-draft','/projects/alpha/task-start',
  ])
  const posted=h.sessions[0].messages.at(-1)!
  expect(apiCalls(h.requests,'messages')[0].body).toEqual({role:'user',text:'检查窄屏标题是否被导航遮挡',
    attachments:[{name:'检查.txt',kind:'text',text:'只传这一份测试说明'}]})
  expect(apiCalls(h.requests,'task-draft')[0].body).toEqual({
    sessionId:'session-a',messageId:posted.id,baseMode:'working-directory',baseRunId:null,
  })
  const start=apiCalls(h.requests,'task-start')[0].body
  expect(start).toMatchObject({
    workflowId:'requirement-driven',baseMode:'working-directory',baseRunId:null,requireLatestSource:true,
    source:{sessionId:'session-a',messageId:posted.id,attachmentIds:[posted.attachments![0].id]},
    requirements:'检查窄屏标题是否被导航遮挡',acceptance:'首页标题清晰可见',
  })
  expect(start.requestId).toMatch(/^[a-z0-9][a-z0-9-]{7,47}$/)
  await expect(page.locator('.host-chat:visible .host-run-link[data-run-id="run-started"]')).toHaveCount(1)
  await expect(page.locator('.host-chat:visible h1')).toContainText('首页调整')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(/只传这一份测试说明|检查窄屏标题是否被导航遮挡/)
  expect(h.unexpected).toEqual([])
})

test('信息不足时追问，已有任务时可编辑提议并清空交接原件，最后只提交一次',async({page})=>{
  const h=await hostFixture(page)
  h.runs.push({...h.runs[0],id:'busy-alpha',sessionId:'session-b',title:'已有任务'})
  await h.goto(route)
  await send(page,'你好')
  await expect(page.locator('.thread')).toContainText('你想在这个项目里推进什么任务？')
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  await page.getByLabel('选择附件',{exact:true}).setInputFiles(files)
  await send(page,'调整窄屏导航')
  await expect(button(page,'调整提议')).toBeVisible()
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  await expect(button(page,'查看正在执行的任务')).toBeVisible()
  h.runs[1].status='done'
  await expect(button(page,'查看正在执行的任务')).toHaveCount(0,{timeout:10000})
  await button(page,'调整提议').click()
  const card=page.getByRole('region',{name:'需求提议'})
  await card.getByLabel('任务名称').fill('校对导航')
  await card.getByLabel('执行要求').fill('控制按钮间距\n适配窄屏')
  await card.getByLabel('验收条件').fill('320 像素可用\n不横向滚动')
  await card.getByRole('button',{name:'检查.txt'}).click()
  await button(page,'保存提议').click()
  await expect(card).toContainText('校对导航')
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  await button(page,'开始执行').click()
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(1)
  expect(apiCalls(h.requests,'task-start')[0].body).toMatchObject({
    title:'校对导航',requirements:'控制按钮间距\n适配窄屏',acceptance:'320 像素可用\n不横向滚动',
    source:{messageId:h.sessions[0].messages.at(-1)!.id,attachmentIds:[]},
  })
  expect(h.unexpected).toEqual([])
})

test('同项目已有运行时显示待执行且不伪造服务端排队，刷新后由用户启动',async({page})=>{
  const h=await hostFixture(page)
  h.runs.push({...h.runs[0],id:'active-alpha',sessionId:'session-b',title:'已有任务'})
  await h.goto(route)
  await send(page,'再做一个页面')
  await expect(page.locator('.host-proposal')).toContainText('尚未进入服务端队列')
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  h.runs[1].status='done'
  await expect(button(page,'重新加载消息')).toHaveCount(0)
  await expect(button(page,'查看正在执行的任务')).toHaveCount(0,{timeout:10000})
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  await button(page,'开始执行').click()
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(1)
})

test('启动回执丢失时以原 requestId 和原字段重试，不重复发送消息或付费整理',async({page})=>{
  let attempts=0
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path.endsWith('/task-start')&&attempts++===0)return {status:503,json:{error:'无法核对启动回执'}}
  }})
  await h.goto(route)
  await send(page,'修复字符间距')
  await expect(page.locator('.host-proposal')).toContainText('无法核对启动回执')
  await expect(button(page,'调整提议')).toHaveCount(0)
  await button(page,'重试启动').click()
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(2)
  const starts=apiCalls(h.requests,'task-start')
  expect(starts[1].body).toEqual(starts[0].body)
  expect(apiCalls(h.requests,'task-draft')).toHaveLength(1)
  expect(apiCalls(h.requests,'messages')).toHaveLength(1)
})

test('错误来源的提案不会执行，可在原消息上重新整理，切换工作流后必须再核对',async({page})=>{
  let broken=true
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path.endsWith('/task-draft')&&broken)return {json:{status:'ready',workflow:{id:'requirement-driven'},title:'错位提案',
      requirements:'不可执行',acceptance:'不可执行',source:{sessionId:'session-b',messageId:ctx.body.messageId,attachmentIds:[]}}}
  }})
  await h.goto(route)
  await send(page,'校对标题')
  await expect(page.locator('.thread')).toContainText('来源与当前会话不一致')
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  broken=false
  await button(page,'重新整理提议').click()
  await expect(button(page,'开始执行')).toBeVisible()
  await button(page,'会话工作流').click()
  await expect(page.getByRole('menuitemradio',{name:'已停用模板'})).toHaveCount(0)
  await page.getByRole('menuitemradio',{name:'项目持续更新'}).click()
  await expect(button(page,'会话工作流')).toContainText('项目持续更新')
  await expect(button(page,'开始执行')).toHaveCount(0)
  await button(page,'重新整理提议').click()
  await button(page,'开始执行').click()
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(1)
  expect(apiCalls(h.requests,'task-start')[0].body.workflowId).toBe('project-maintenance')
  expect(apiCalls(h.requests,'messages')).toHaveLength(1)
})

test('已验快照只用服务端指定的 acceptedRunId，无 baseMode，来源版本不替换起点',async({page})=>{
  const versions=['first','second'].map((runId,index)=>({
    runId,kind:'accepted',versionNumber:index+1,snapshotSha256:'d'.repeat(64),title:'快照 '+runId,artifacts:[],
  }))
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path==='/workspace') {
      const workspace=h.workspace()
      Object.assign(workspace.projects[0].maintenance,{acceptedRunId:'first'})
      return {json:workspace}
    }
    if(ctx.path==='/projects/alpha/versions')return {json:{versions}}
  }})
  await h.goto(route)
  await expect(button(page,'选择起始版本')).toContainText('已验 V1')
  await send(page,'基于之前确认的版本修订')
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(1)
  for(const url of ['task-draft','task-start']){
    const {body}=apiCalls(h.requests,url)[0]
    expect(body.baseRunId).toBe('first')
    expect(body).not.toHaveProperty('baseMode')
  }
})

test('保存消息失败保留编辑内容，结果不明时避免重复发信',async({page})=>{
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.method==='POST'&&ctx.path.endsWith('/messages'))return {status:500,json:{error:'消息保存失败'}}
  }})
  await h.goto(route)
  await send(page,'请先核对存储状态')
  await expect(field(page)).toHaveValue('请先核对存储状态')
  await expect(button(page,'发送需求')).toBeDisabled()
  await expect(page.locator('.compose-box')).toContainText('消息保存失败')
  await field(page).press('Enter')
  await button(page,'核对会话').click()
  await button(page,'保留草稿').click()
  expect(apiCalls(h.requests,'messages')).toHaveLength(1)
  expect(apiCalls(h.requests,'task-draft')).toHaveLength(0)
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
})

test('内部上下文不作用户发言，消息回执正文或附件错位时不整理也不启动',async({page})=>{
  let scenario=0
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.method!=='POST'||!ctx.path.endsWith('/messages'))return
    const file={kind:'text',text:files[0].buffer.toString(),id:'a-confirmed',name:'脱敏名称.txt'}
    if(++scenario===4)return
    return {status:201,json:{
      id:'m-confirmed',role:'user',text:scenario===1?'不是原消息':ctx.body.text,
      attachments:[scenario===2?{...file,kind:'image'}:scenario===3?{...file,id:''}:file],
    }}
  }})
  h.sessions[0].messages.push(Object.assign({
    id:'m-context',role:'assistant',text:'上轮内部摘录，不应展示',created_at:1797153000,
  },{session_context:true}))
  await h.goto(route)
  await expect(page.locator('.thread')).toContainText('星港首页的标题要清楚。')
  await expect(page.locator('.thread')).not.toContainText('上轮内部摘录')
  await page.getByLabel('选择附件',{exact:true}).setInputFiles(files)
  for(let i=0;i<3;i++){
    await send(page,'复核原件和消息')
    await expect(button(page,'保留草稿')).toBeVisible()
    await expect(button(page,'移除 检查.txt')).toBeVisible()
    await expect(field(page)).toHaveValue('复核原件和消息')
    await button(page,'保留草稿').click()
  }
  expect(apiCalls(h.requests,'task-draft')).toHaveLength(0)
  expect(apiCalls(h.requests,'task-start')).toHaveLength(0)
  await send(page,'复核原件和消息')
  await expect.poll(()=>apiCalls(h.requests,'task-start').length).toBe(1)
  expect(h.unexpected).toEqual([])
})

test('外部会话更新通过共享工作区同步，后台不主动读取，回来保留草稿',async({page})=>{
  const h=await hostFixture(page)
  await h.goto(route)
  const reads=()=>h.requests.filter(r=>r.method==='GET'&&r.path==='/sessions/session-a/messages').length
  const visible=(value:boolean)=>page.evaluate(visible=>{
    Object.defineProperty(document,'hidden',{configurable:true,value:!visible})
    document.dispatchEvent(new Event('visibilitychange'))
  },value)
  await expect(page.locator('.thread')).toContainText('已收到星港首页的要求。')
  await expect(page.locator('.host-chat .lucide-refresh-cw')).toHaveCount(0)
  await field(page).fill('暂不发送')
  h.sessions[0].messages.push({id:'m-pushed',text:'服务已补充的内容',role:'assistant',created_at:1797153010})
  await expect(page.locator('.thread')).toContainText('服务已补充的内容',{timeout:10000})
  await expect(field(page)).toHaveValue('暂不发送')
  await visible(false)
  const before=reads()
  h.sessions[0].messages.push({id:'m-resumed',text:'后台期间新消息',role:'assistant',created_at:1797153020})
  await page.waitForTimeout(350)
  expect(reads()).toBe(before)
  await visible(true)
  await expect(page.locator('.thread')).toContainText('后台期间新消息')
  await expect(field(page)).toHaveValue('暂不发送')
  expect(apiCalls(h.requests,'messages')).toHaveLength(0)
})
