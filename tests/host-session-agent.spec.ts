import {expect,test} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const route='?project=alpha&session=session-a'
const agent={sessionDrafts:true,sessionAgent:true,submitDraft:true,savedWork:true,manageNavigation:true}

test('主会话在未关联目录时也能提问，发送一次，按服务端回复恢复，不自行生成任务',async({page})=>{
  let draft={text:'',version:0}
  let messages:any[]=[]
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:agent}}
    if(r.path==='/sessions/session-a/draft'){
      if(r.method==='GET')return {json:draft}
      expect(r.body.discussion).toBeUndefined()
      expect(r.body.defer).toBeUndefined()
      draft={text:r.body.text,version:draft.version+1}
      return {json:draft}
    }
    if(r.path==='/sessions/session-a/messages'){
      if(r.method==='GET')return {json:{messages}}
      expect(r.body.submitDraft).toEqual({projectId:'alpha',workflowId:'requirement-driven',agent:true})
      const sent={id:'m-000000000110',role:'user',text:draft.text,requestId:r.body.requestId,
        draftSubmission:{...r.body.submitDraft,version:draft.version}}
      draft={text:'',version:draft.version+1}
      messages=[sent,{id:'m-000000000111',role:'assistant',reply_to:sent.id,reasoning:'测试回复片段',text:'可以，先聊取舍。'}]
      return {json:{...sent,pendingWork:{agent:true,defer:false}}}
    }
  }})
  h.folders.delete('alpha')
  await h.goto(route)
  const send=page.getByRole('button',{name:'发送消息',exact:true})
  await page.getByRole('textbox',{name:'会话输入框'}).fill('先聊聊这个方案，可以吗？')
  await send.click()
  const thread=page.getByRole('log',{name:'会话消息'})
  await expect(thread).toContainText('可以，先聊取舍。')
  await expect(thread).not.toContainText('从最新消息整理提议')
  await expect(page.getByRole('button',{name:/只讨论|先记录|发送需求/})).toHaveCount(0)
  await page.reload()
  await expect(thread).toContainText('可以，先聊取舍。')
  expect(h.requests.filter(r=>r.method==='POST').map(r=>r.path)).toEqual(['/sessions/session-a/draft','/sessions/session-a/messages'])
  expect(h.unexpected).toEqual([])
})

test('已验版本的回答和查阅步骤都打开同版本只读源码，不回退到工作目录',async({page})=>{
  const version='project-maintenance-0123456789abcdef'
  const article='/projects/alpha/versions/'+version+'/source-file'
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/sessions/session-a/messages')return {json:{messages:[
      {role:'assistant',text:'[定位](src/entry.ts:1)',id:'sample',agentBase:{baseRunId:version},
        events:[{type:'session_action',tool:'read',subject:'src/entry.ts',ok:true}]},
    ]}}
    if(r.path===article&&r.query.get('path')==='src/entry.ts')return {
      body:'snapshotSourceOnly',headers:{'content-type':'text/plain;charset=UTF-8'},
    }
  }})
  await h.goto(route)
  const thread=page.getByRole('log',{name:'会话消息'})
  await thread.getByText('执行了 1 个步骤').click()
  await thread.getByRole('link',{name:'src/entry.ts'}).click()
  await expect(page.locator('.preview-desk:visible')).toContainText('snapshotSourceOnly')
  await thread.getByRole('link',{name:'定位',exact:true}).click()
  await expect(page.locator('.preview-desk:visible')).toContainText('snapshotSourceOnly')
  await expect(page.getByRole('button',{name:'编辑',exact:true})).toHaveCount(0)
  expect(h.requests.some(r=>r.path.includes('/repository'))).toBe(false)
  expect(h.unexpected).toEqual([])
})

test('分工只呈现服务器决定，模板不竖排，未获启动回执不显示已派工',async({page})=>{
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{sessionAgent:true,savedWork:true}}}
    if(r.path==='/sessions/session-a/messages')return {json:{messages:[{role:'user',text:'按这个方案改。',id:'orig'}],
      work:[{id:'work-demo',status:'queued',title:'完善项目',workflow:{id:'requirement-driven'},revision:1,
        source:{sessionId:'session-a',messageId:'orig',attachmentIds:[]},base:{baseMode:'working-directory',baseRunId:null},
        requirements:'更新两项',acceptance:'均验收',sessionPlan:{mode:'develop',summary:'按两项成果组织',
          assignments:[{template:'docs',task:'补充操作说明，说明不同功能入口的使用方式。'.repeat(5),acceptance:'与现有实现一致'},
            {template:'page',task:'精简页面',acceptance:'窄栏可读'}]}}]}}
  }})
  await page.setViewportSize({width:880,height:710})
  await h.goto(route)
  const thread=page.getByRole('log',{name:'会话消息'})
  await thread.getByText('分工方案 · 2 项').click()
  await expect(thread.locator('.fc-agent-template')).toHaveText(['docs','page'])
  expect(await thread.locator('.fc-agent-template').first().evaluate(el=>el.offsetHeight)).toBeLessThan(32)
  await expect(thread.getByText('撤回排队')).toBeVisible()
  await expect(thread.locator('[aria-label="已下发需求"]')).toHaveCount(0)
  expect(h.requests.filter(r=>r.method==='POST')).toEqual([])
})
