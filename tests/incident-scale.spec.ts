import { test, expect } from 'playwright/test'
import {pathToFileURL} from 'node:url'
const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
test.beforeEach(async({page})=>{
  await page.clock.install()
  await page.addInitScript(()=>{
 const folders:unknown[]=[],feedback:Record<string,unknown>={}
 const now=Date.now()
 for(let n=1;n<=60;n++){
  const num=String(n).padStart(2,'0'),id='local-stress-'+num, project='并发样例 '+num,sid='session-'+num
  folders.push({repo:{id,project,path:project,branches:[],summary:'隔离演示数据'},sessionId:sid})
  const rid='stress-'+num,title='核对分组 '+num+' 的交付记录'
  const workers=Array.from({length:41},(_,i)=>{
    const work={id:'w'+i,parent:i?'w'+Math.floor((i-1)/5):undefined,task:i?'分支 '+i+' 的交付检查':title,
      name:i?'并发审查':'项目主控',state:i?'waiting':'running',action:i?'等待派发':'汇总任务',glyph:i?'review':'control',instruction:title}
    if(i===32)Object.assign(work,{stopped:true,error:'第 '+num+' 组的校验回执缺失'})
    return work
  })
  const messageId='source-'+num
  const run={id:rid,requestId:'request-'+messageId,projectId:id,sessionId:sid,project,workflow:'全栈开发',workflowId:'fullstack',elapsed:0,
    title,workers,status:'running',submittedAt:now-8300-n,source:{sessionId:sid,messageId,attachmentIds:[]},
    sample:{request:title,reply:'预演',artifactTitle:title,paragraphs:[]}}
  feedback[sid]=[{id:messageId,body:title,execution:run,runId:rid}]
 }
 localStorage.setItem('workbench.v1.folders',JSON.stringify(folders))
 localStorage.setItem('workbench.v1.feedback',JSON.stringify(feedback))
})
})

test('60 个项目并发定位同名实例，替换后仍能按原始失败原因搜到唯一记录',async({page})=>{
  await page.goto(base+'#dispatch/issues/stress-55/w32')
  const field=page.getByLabel('搜索异常')
  await expect(page.locator('.incident-line')).toHaveCount(60)
  await page.getByRole('button',{name:'显示更多记录'}).click()
  await expect(page.locator('.incident-line')).toHaveCount(63)
  await field.fill('并发样例 55 回执')
  await field.press('Enter')
  const row=page.locator('.incident-row')
  await expect(row).toHaveCount(1)
  await expect(page.locator('.details')).toContainText('第 55 组的校验回执缺失')
  await expect(page.locator('.vertex')).toHaveCount(4)
  await page.getByRole('button',{name:'替换 Worker',exact:true}).click()
  await expect(row).toContainText('恢复中')
  await page.clock.fastForward(46000)
  await expect(row).toContainText('已恢复')
  await expect(row).toContainText('第 55 组的校验回执缺失')
  await field.fill('并发样例 56 回执')
  await expect(row).toHaveCount(1)
  await expect(row).toContainText('待处理')
})

test('跨项目组合检索按页渲染，可翻页定位并区分同名实例',async({page})=>{
  await page.goto(base)
  await page.keyboard.press('Control+k')
  const input=page.getByRole('textbox',{name:'搜索内容'})
  const rows=page.locator('.search-results button')
  await input.fill('并发审查')
  await expect(page.locator('.search-paging')).toContainText('1–40 / 2400')
  await expect(rows).toHaveCount(40)
  await input.press('PageDown')
  await expect(page.locator('.search-paging')).toContainText('41–80 / 2400')
  await expect(rows.first()).toContainText('并发样例 02')
  await input.press('PageUp')
  await input.press('ArrowUp')
  await expect(rows.last()).toHaveAttribute('aria-current','true')
  await expect(page.locator('.search-paging')).toContainText('2361–2400 / 2400')
  await input.fill('并发样例 55 回执')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('第 55 组的校验回执缺失')
  await input.fill('stress-55 w32')
  await expect(rows).toHaveCount(1)
  await input.press('Enter')
  await expect(page.locator('.details h3')).toContainText('分支 32')
  await expect(page.locator('.details')).toContainText('并发样例 55')
  await expect(page.locator('.run-line.current')).toBeInViewport()
})

test('窄窗口从长菜单按编号、项目名检索切换，输入时不误触操作',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await page.goto(base)
  await page.getByRole('button',{name:'选择运行任务'}).click()
  const run=page.getByRole('searchbox',{name:'搜索运行、项目或工作流'})
  await run.fill('stress-48')
  await expect(page.getByRole('menuitemradio')).toHaveCount(1)
  await run.press('Enter')
  await expect(page.locator('.run-picker')).toContainText('核对分组 48')
  await page.getByRole('button',{name:'按项目筛选'}).click()
  const project=page.getByRole('searchbox',{name:'搜索项目名称'})
  await project.fill('不存在的项目')
  await expect(page.locator('.choice-empty')).toBeVisible()
  await project.press('Enter')
  await expect(project).toBeVisible()
  await project.fill('样例 56')
  await project.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(page.locator('.project-select')).toContainText('并发样例 56')
  await expect(page.locator('.run-button')).toHaveCount(1)
})
