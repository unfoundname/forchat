import {expect,test} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

test('重开页面只采用服务端草稿，过期窗口不能覆盖新版本',async({page})=>{
  let draft={version:0,text:'服务器原稿',defer:true,attachments:[] as unknown[]}
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{sessionDrafts:true}}}
    if(r.path==='/sessions/session-a/draft'){
      if(r.method==='GET')return {json:draft}
      if(r.body.version!==draft.version)return {status:409,json:{error:'另一个窗口已更新此草稿'}}
      draft={...draft,...r.body,version:draft.version+1}
      return {json:draft}
    }
  }})
  await h.goto('?project=alpha&session=session-a')
  const field=page.getByRole('textbox',{name:'会话输入框'})
  await expect(field).toHaveValue('服务器原稿')
  await field.fill('待办明细仅保存在服务端')
  await expect.poll(()=>draft.text).toBe('待办明细仅保存在服务端')
  await page.reload()
  await expect(field).toHaveValue('待办明细仅保存在服务端')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(draft.text)
  draft={...draft,version:draft.version+1,text:'新窗口改动'}
  await field.fill('我的编辑')
  await expect(page.getByRole('alert')).toContainText('另一个窗口')
  await expect(field).toHaveValue('我的编辑')
  expect(draft.text).toBe('新窗口改动')
  await page.getByRole('button',{name:'采用服务端草稿'}).click()
  await expect(field).toHaveValue('新窗口改动')
  expect(h.unexpected).toEqual([])
})


test('即使合法的偏好键被写入业务对象也不会恢复为工作台数据',async({page})=>{
  await page.addInitScript(()=>{
    const bad=JSON.stringify({message:'虚假派工',approval:'passed'})
    localStorage.setItem('forchat.ui.v1.collapsed',bad)
    localStorage.setItem('forchat.ui.v1.theme',bad)
    localStorage.setItem('forchat.ui.v1.preview-width',bad)
  })
  const h=await hostFixture(page)
  await h.goto('?project=alpha&session=session-a')
  await expect(page.locator('.thread:visible')).toContainText('星港首页的标题要清楚。')
  await expect(page.locator('body')).not.toContainText('虚假派工')
  expect(await page.evaluate(()=>localStorage.getItem('forchat.ui.v1.theme'))).toBe('"system"')
  expect(await page.evaluate(()=>localStorage.getItem('forchat.ui.v1.collapsed'))).toBe('[]')
  expect(h.unexpected).toEqual([])
})


test('模型和视觉设置只写入服务端，收到回执后清掉密钥输入',async({page})=>{
  const sample='fixture-settings-not-a-real-key'
  let settings={model:'fixture-model',has_api_key:false,vision:false}
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{settings:true}}}
    if(r.path==='/settings'){
      if(r.method==='POST'){
        expect(r.body.DEEPSEEK_API_KEY).toBe(sample)
        settings={model:r.body.FORCHAT_MODEL,vision:r.body.vision,has_api_key:true}
      }
      return {json:settings}
    }
  }})
  await h.goto()
  await page.getByRole('button',{name:'设置',exact:true}).click()
  await page.getByLabel('工作流模型', {exact:true}).fill('new-local-model')
  await page.getByLabel('模型密钥',{exact:true}).fill(sample)
  await expect(page.getByRole('checkbox',{name:'模型读图'})).toHaveCount(0)
  await page.getByRole('button',{name:'保存运行设置',exact:true}).click()
  await expect(page.getByLabel('模型密钥',{exact:true})).toHaveValue('')
  expect(settings).toEqual({model:'new-local-model',has_api_key:true,vision:true})
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(/fixture-settings|new-local-model/)
  expect(h.unexpected).toEqual([])
})


test('节点修改以服务端摘要另存草稿，创建失败保留编辑，原版本不受影响',async({page})=>{
  let input:any,conflict=true
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workflow-templates')return {json:{templates:[{
      id:'solo',name:'测试流程',revisionHistory:true,enabled:true,entry:'root',version:1,
      nodes:[{name:'root',role:'root',canSpawn:[],tools:[]}],edges:[]}]}}
    if(r.path==='/workflows/solo/nodes/root')return {json:{name:'root',version:1,raw:{role:'启动'},
       effective:{role:'启动'},baseDigest:'d'.repeat(64)}}
    if(r.path==='/workflows/solo/nodes/root/draft'){
      input=r.body
      if(conflict)return {status:409,json:{error:'当前定义已变化'}}
      return {status:201,json:{id:'next',baseId:'solo',version:2,diff:'diff',validation:'configuration-passed'}}
    }
  }})
  await h.goto('?workflow=solo')
  await page.getByRole('button',{name:'root',exact:true}).click()
  await page.getByRole('button',{name:'编辑节点'}).click()
  const prompt=page.getByRole('textbox',{name:'节点指令'})
  await prompt.fill('调整为先派发')
  await page.getByRole('button',{name:'另存工作流草稿'}).click()
  await expect(page.getByText('当前定义已变化')).toBeVisible()
  await expect(prompt).toHaveValue('调整为先派发')
  expect(input).toEqual({baseDigest:'d'.repeat(64),raw:{role:'启动'},roleText:'调整为先派发'})
  expect(h.unexpected).toEqual([])
})


for(const flag of ['discussion','defer'] as const){
  test('输入框移除模式按钮，旧草稿只在发送时取消 '+flag,async({page})=>{
    let draft={version:3,text:'检查窄屏布局',[flag]:true,attachments:[]}
    const h=await hostFixture(page,{api:r=>{
      if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{
        discussion:true,sessionDrafts:true,submitDraft:true,
      }}}
      if(r.path==='/sessions/session-a/draft'){
        if(r.method==='GET')return {json:draft}
        expect(r.body).toMatchObject({version:3,text:draft.text,defer:false,discussion:false})
        expect(r.body.attachments).toBeUndefined()
        draft={...draft,...r.body,version:draft.version+1}
        return {json:draft}
      }
      if(r.path==='/sessions/session-a/messages'&&r.method==='POST'){
        expect(r.body.draftVersion).toBe(4)
        const msg={id:'m-000000000005',role:'user' as const,text:draft.text,created_at:1797155000,
          requestId:r.body.requestId,draftSubmission:{...r.body.submitDraft,version:draft.version}}
        h.sessions[0].messages.push(msg)
        return {json:msg}
      }
    }})
    await h.goto('?project=alpha&session=session-a')
    const field=page.getByRole('textbox',{name:'会话输入框'})
    await expect(field).toHaveValue(draft.text)
    await expect(page.getByRole('button',{name:/仅记录需求|先记录|只讨论/})).toHaveCount(0)
    await expect(page.getByLabel('选择附件',{exact:true})).toHaveCount(1)
    expect(h.requests.filter(r=>r.method==='POST')).toEqual([])
    await page.getByRole('button',{name:'发送需求'}).click()
    await expect(field).toHaveValue('')
    expect(h.requests.filter(r=>r.method==='POST').map(r=>r.path)).toEqual([
      '/sessions/session-a/draft','/sessions/session-a/messages',
    ])
    expect(h.unexpected).toEqual([])
  })
}

test('按需求查看只展示当前负责人，旧实例与独验保留在执行视角',async()=>{
  const {projectGraph}=await import('../src/forchat/graph/projection')
  const nodes=[
    {id:'a',parent:null,template:'root',workId:'root',delivery:1},
    {id:'b',parent:'a',template:'work',workId:'root/list',replacedBy:'c',delivery:1},
    {id:'c',parent:'a',template:'work',workId:'root/list',replaces:'b',delivery:1},
    {id:'d',parent:'a',template:'reviewer',delivery:1},
  ]
  expect(projectGraph('one',nodes).workers?.map(row=>row.id)).toEqual(['a','b','c','d'])
  expect(projectGraph('one',nodes,true).workers?.map(row=>row.id)).toEqual(['a','c'])
})


test('定向指令与替换绑定正在观察的实例和交付轮次',async()=>{
  const {command,receipt}=await import('../src/forchat/graph/commandProtocol')
  const target={projectId:'p',run:{id:'run-local',status:'running'},worker:{name:'读数',parent:'root',id:'work1',
    delivery:2,task:'面板',status:'running'},executor:'running',finished:false,guarded:true,requestId:'stable-key-1'}
  const payload=command(target,'direct','请处理空数据')
  expect(payload.path).toBe('/runs/run-local/message')
  expect(payload.payload).toEqual({worker_id:'work1',delivery:2,text:'请处理空数据',requestId:'stable-key-1'})
  expect(command(target,'replace','').payload).toEqual({delivery:2})
  expect(()=>receipt(target,'direct',202,{worker_id:'root',run_id:'run-local',queued:true})).toThrow()
})


test('工作流比较沿用服务端修订链，原定义没有变化',async({page})=>{
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workflow-templates')return {json:{templates:['one','two'].map(id=>({
      id,name:id,revisionHistory:true,enabled:id==='one',draft:id==='two',entry:'root',
      version:id==='one'?1:2,nodes:[{name:'root',tools:[],canSpawn:[]}],edges:[],
    }))}}
    if(r.path==='/workflows')return {json:{workflows:[]}}
    if(r.path==='/workflows/two/history')return {json:{revisions:[
      {id:'two',version:2,node:'root',baseId:'one',baseDigest:'ab'.repeat(32),
       diff:'- 条件一\n+ 条件二',validation:'configuration-passed',evaluation:'pending'},
      {id:'one',version:1,name:'初版'}]}}
    if(r.path.endsWith('/definition'))return {json:{workers:{root:{role:r.path.split('/')[2]}}}}
  }})
  await h.goto('?workflow=two&page=compare')
  await expect(page.getByText(/来源工作流\s+one/)).toBeVisible()
  await expect(page.getByText('配置已验证 · 尚未评测')).toBeVisible()
  await expect(page.locator('body')).toContainText('条件二')
  expect(h.requests.some(r=>r.method!=='GET')).toBe(false)
  expect(h.unexpected).toEqual([])
})


test('预览只使用服务端返回的独立本机地址，主窗口地址不能嵌入',async({page})=>{
  let open=false
  const versions=()=>({versions:[{kind:'accepted',versionNumber:1,runId:'run-beta',
    snapshotSha256:'a'.repeat(64),canPreview:true,
    preview:{status:open?'ready':'stopped',url:open?page.url():null}}]})
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{projectPreviews:true}}}
    if(r.path==='/projects/beta/versions')return {json:versions()}
    if(r.path==='/projects/beta/previews'){
      expect(r.body.commit).toBe('run-beta')
      open=r.body.action==='start'
      return {json:versions()}
    }
  }})
  await h.goto('?project=beta&page=delivery&run=run-beta')
  await page.getByRole('button',{name:'网页预览',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('独立')
  await expect(page.locator('iframe')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
})


test('只有后端确认能恢复的中断工作可回到原运行，不能误开新轮次',async()=>{
  const {available,command}=await import('../src/forchat/graph/commandProtocol')
  const target={run:{id:'run-local',status:'interrupted',raw:{canResume:true}},projectId:'p',executor:'interrupted',finished:false}
  expect(available(target,'resume')).toBe(true)
  expect(command(target,'resume','')).toEqual({path:'/runs/run-local/resume',payload:{expectedState:'interrupted'}})
  expect(available({...target,finished:true},'resume')).toBe(false)
  expect(available({...target,run:{id:'old',status:'interrupted'}},'resume')).toBe(false)
})


test('历史提议在刷新后仍能编辑、排队和撤回，不提前生成运行',async({page})=>{
  const row={id:'work-1',title:'旧提议',status:'ready',revision:1,
    requirements:'读数',acceptance:'合计 7',base:{baseMode:'working-directory',baseRunId:null},
    workflow:{id:'requirement-driven'},source:{sessionId:'session-a',messageId:'original',attachmentIds:[]}}
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{savedWork:true,projectQueue:true}}}
    if(r.path==='/sessions/session-a/messages')return {json:{messages:[
      {id:'original',role:'user',text:'原始要求'},{id:'other',role:'user',text:'其他想法'}],work:[row]}}
    if(r.path.endsWith('/task-draft')){
      if(r.body.action==='save'){row.title=r.body.title;row.revision++}
      if(r.body.action==='cancel'){row.status='cancelled';row.revision++}
      return {json:{work:row}}
    }
    if(r.path.endsWith('/task-start')){
      if(r.body.workId!==row.id||r.body.revision!==row.revision)return {status:409,json:{error:'提议已变化'}}
      row.status='queued'
      return {status:202,json:{queued:true,position:1,workId:row.id,revision:row.revision}}
    }
  }})
  await h.goto('?project=alpha&session=session-a')
  await page.getByRole('button',{name:'调整提议'}).click()
  await page.getByRole('textbox',{name:'任务名称'}).fill('重新命名')
  await page.getByRole('button',{name:'保存提议'}).click()
  await expect.poll(()=>row.title).toBe('重新命名')
  await page.reload()
  await expect(page.getByText('重新命名',{exact:true})).toBeVisible()
  await page.getByRole('button',{name:'开始执行'}).click()
  await expect(page.getByText(/已排队/).first()).toBeVisible()
  await page.reload()
  await page.getByRole('button',{name:'撤回排队'}).click()
  await expect.poll(()=>row.status).toBe('cancelled')
  expect(h.requests.some(r=>r.path.includes('/runs/work-1/'))).toBe(false)
})


test('用户认可只针对服务端发布的快照，重开仍能查到，反馈不覆盖机器结论',async({page})=>{
  const snapshotSha256='a'.repeat(64)
  let approved=false
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace'){
      const data=h.workspace()
      const row=data.projects.find(p=>p.id==='beta')!.runs.find(run=>run.id==='run-beta')!
      Object.assign(row,{snapshotSha256,versionNumber:1,humanReview:{status:approved?'approved':'pending'}})
      return {json:{...data,capabilities:{humanReview:true}}}
    }
    if(r.path==='/runs/run-beta/graph')return {json:{finished:true,nodes:[],timeline:[],
      delivery:{verdict:'PASS',summary:'页面检查已签收',files:[],checks:[],handoffs:[]}}}
    if(r.path==='/projects/beta/runs/run-beta/review'){
      approved=r.body.snapshotSha256===snapshotSha256
      return {json:{status:'approved',snapshotSha256}}
    }
  }})
  await h.goto('?project=beta&page=delivery&run=run-beta')
  await page.getByRole('button',{name:'验收通过',exact:true}).click()
  await expect.poll(()=>approved).toBe(true)
  await page.reload()
  await expect(page.getByText('用户已验收',{exact:true}).first()).toBeVisible()
  await expect(page.getByText('PASS',{exact:true})).toBeVisible()
  expect(h.unexpected).toEqual([])
})
