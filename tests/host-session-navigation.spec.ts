import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const side=(page:Page,name:string)=>page.locator('.sidebar').getByRole('button',{name,exact:true})
const action=(page:Page,name:string)=>page.getByRole('menuitem',{name,exact:true})

test('项目按行收展、双击进入，本页保留所有运行，工作区标签从主区开始',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha&session=session-a')
  const sidebar=page.locator('.sidebar')
  const a=side(page,'星港项目'),b=side(page,'山谷项目')
  await expect(a).toHaveAttribute('aria-expanded','true')
  await expect(b).toHaveAttribute('aria-expanded','false')
  await expect(sidebar.locator('kbd')).toHaveCount(0)
  await expect(sidebar.getByRole('button',{name:/全部项目|打开文件夹|新建会话/})).toHaveCount(0)
  await expect(sidebar.getByText('整理山谷资料')).toHaveCount(0)
  await a.click()
  await expect(side(page,'通知修订')).toHaveCount(0)
  await a.click()
  await expect(side(page,'通知修订')).toBeVisible()
  await b.click()
  await expect(side(page,'文档归档')).toBeVisible()
  await expect(side(page,'通知修订')).toHaveCount(0)
  await expect(page.locator('.host-chat:visible h1')).toHaveText('首页调整')
  await a.click()
  await expect(side(page,'通知修订')).toBeVisible()
  await b.dblclick()
  await expect(page.locator('.fc-project:visible h1')).toHaveText('山谷项目')
  await expect(page.locator('.fc-launch-row')).toContainText('整理山谷资料')
  await expect(page.getByPlaceholder('搜索任务、工作流或运行编号')).toHaveCount(0)
  await expect(page.locator('.fc-project:visible')).not.toContainText('关联文件夹')
  await page.keyboard.press('Control+k')
  await expect(page.getByRole('dialog',{name:'搜索'})).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('button',{name:'新建工作区标签页'}).click()
  await expect(page.locator('.caption .work-tabs-strip')).toBeVisible()
  for(const width of [1550,920]){
    await page.setViewportSize({width,height:780})
    const x=await sidebar.evaluate(el=>el.getBoundingClientRect().right)
    const tab=await page.locator('.caption .work-tabs-strip').evaluate(el=>el.getBoundingClientRect().left)
    expect(Math.abs(tab-x)).toBeLessThan(2)
  }
  await page.getByRole('button',{name:'收起侧栏'}).click()
  await expect(page.locator('.caption .work-tabs-strip').evaluate(el=>el.getBoundingClientRect().left)).resolves.toBeLessThan(180)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('省略号不会跳页或收起项目，编辑会话和归档、恢复使用服务端归属',async({page})=>{
  let archived=false
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace'){
      const state=h.workspace()
      state.projects[0].archived=archived
      return {json:{...state,capabilities:{manageNavigation:true}}}
    }
    if(r.path==='/projects/alpha/navigation'){
      archived=r.body.action==='archive'
      return {json:{id:'alpha',archived}}
    }
    if(r.path==='/sessions/session-b/navigation'){
      h.sessions[1].title=r.body.title
      return {json:{saved:true}}
    }
  }})
  await h.goto('?project=alpha&session=session-a')
  await side(page,'项目操作 · 星港项目').click()
  for(const name of ['置顶项目','本地项目设置','在资源管理器中打开','归档项目'])await expect(action(page,name)).toBeVisible()
  await expect(page.getByRole('menuitem',{name:/删除|移除/})).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(side(page,'项目操作 · 星港项目')).toBeFocused()
  await side(page,'会话操作 · 通知修订').click()
  await expect(action(page,'关联文件夹')).toHaveCount(0)
  await action(page,'编辑').click()
  await page.getByRole('textbox',{name:'会话名称'}).fill('提醒改版')
  await page.getByRole('button',{name:'保存',exact:true}).click()
  await expect(side(page,'提醒改版')).toBeVisible()
  await expect(page.locator('.host-chat:visible h1')).toHaveText('首页调整')
  await side(page,'项目操作 · 星港项目').click()
  await action(page,'归档项目').click()
  await page.getByRole('button',{name:'归档',exact:true}).click()
  await expect(side(page,'星港项目')).toHaveCount(0)
  await side(page,'设置').click()
  await page.locator('.fc-archive summary').click()
  await page.getByRole('button',{name:'恢复',exact:true}).click()
  await page.getByRole('dialog',{name:'恢复项目'}).getByRole('button',{name:'恢复',exact:true}).click()
  await expect(side(page,'星港项目')).toBeVisible()
  expect(h.requests.filter(r=>r.method==='POST').map(r=>r.body)).toEqual([
    {action:'rename',title:'提醒改版'},{action:'archive'},{action:'restore'},
  ])
  expect(h.unexpected).toEqual([])
})

test('新建对话沿用当前项目，全局调度先选项目，不往别处发送',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha&session=session-a')
  await side(page,'新建对话').click()
  await expect(page.locator('.host-chat:visible h1')).toHaveText('新会话')
  await expect(page).toHaveURL(/project=alpha.*session=new-session-1/)
  await side(page,'全局调度').click()
  await side(page,'新建对话').click()
  await action(page,'山谷项目').click()
  await expect(page).toHaveURL(/project=beta.*session=new-session-2/)
  await expect(side(page,'山谷项目')).toHaveAttribute('aria-expanded','true')
  await expect(side(page,'新会话')).toHaveAttribute('aria-current','page')
  expect(h.requests.filter(r=>r.method==='POST').map(r=>r.body.project_id)).toEqual(['alpha','beta'])
  expect(h.unexpected).toEqual([])
})

test('用户 Session 展示真实回复和对应需求的思考，支持进度、重开、隔离和纯文本',async({page})=>{
  let phase=1
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace'){
      const snapshot=h.workspace()
      Object.assign(snapshot.projects[0].sessions[0],{thinkingRevision:phase===3?0:phase,updatedAt:phase===3?120:100})
      return {json:{...snapshot,capabilities:{savedWork:true}}}
    }
    if(r.path==='/sessions/session-a/messages'){
      const turn={id:'m-000000000009',role:'user',text:'多加一列'}
      const live=phase<3?{pendingWork:{defer:false},workReasoning:phase===1?'测试流 A':'测试流 AB'}:{}
      const work=phase===3?[{id:'w-1',revision:1,status:'needs_input',base:{baseRunId:null},
        source:{sessionId:'session-a',messageId:turn.id},question:'需要哪一列？',reasoning:'保存的测试片段 ABC'}]:[]
      return {json:{messages:[
        {id:'m-000000000001',role:'assistant',text:'第一条回答',reasoning:'<img src="/stray">已有回复提供的片段'},
        {id:'m-000000000002',role:'assistant',text:'没有提供思考'},
        {id:'m-000000000008',role:'system',text:'内部',reasoning:'不可见',session_context:true},
        {...turn,...live},
      ],work}}
    }
  }})
  await h.goto('?project=alpha&session=session-a')
  const thread=page.getByRole('log',{name:'会话消息'})
  const thought=thread.locator('.fc-thinking')
  await expect(thought).toHaveCount(2)
  await expect(thought.first().locator('.fc-thinking-body')).not.toBeVisible()
  await thought.first().locator('summary').click()
  await expect(thought.first()).toContainText('<img src="/stray">已有回复提供的片段')
  await expect(thought.first().locator('img')).toHaveCount(0)
  await expect(thread).not.toContainText('不可见')
  await thought.last().getByText('思考中').click()
  await expect(thought.last()).toContainText('测试流 A')
  phase=2
  await expect(thought.last()).toContainText('测试流 AB',{timeout:7000})
  await expect(thought.last().locator('.fc-thinking-body')).toBeVisible()
  phase=3
  await expect(thread).toContainText('需要哪一列？',{timeout:7000})
  await expect(thought.last()).toContainText('保存的测试片段 ABC')
  await expect(thread).not.toContainText('测试流 AB')
  await side(page,'通知修订').click()
  await expect(thread).toContainText('星港通知只展示一次')
  await expect(thought).toHaveCount(0)
  await side(page,'首页调整').click()
  await page.reload()
  await expect(thought).toHaveCount(2)
  await thought.last().getByText('思考过程').click()
  await expect(thought.last().locator('.fc-thinking-body')).toHaveText('保存的测试片段 ABC')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(/测试片段|已有回复提供的片段/)
  expect(h.requests.filter(r=>r.method!=='GET')).toEqual([])
  expect(h.unexpected).toEqual([])
})
