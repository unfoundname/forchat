import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const editor=(p:Page)=>p.getByLabel('会话输入框',{exact:true})
const search=(p:Page)=>p.getByLabel('搜索会话内容')
const first='第一个锚点和第二个锚点各在左栏。'
const second='已把锚点放在项目栏上方。'
async function setup(page:Page) {
  await page.goto(base+'#session/voice')
  await page.evaluate(({first,second})=>{
    const voice=Array.from({length:104},(_,i)=>({
      id:'line-'+i,created:Date.now()-(104-i)*10000,
      body:i===5?first:'第 '+i+' 条讨论内容',answer:i===9?second:'第 '+i+' 轮已记录',
    }))
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({voice}))
  },{first,second})
  await page.reload()
  await expect(page.locator('.turn')).toHaveCount(104)
}
const match=(p:Page)=>p.evaluate(()=>{
  const selection=CSS.highlights.get('thread-source')
  const hit=selection&&[...selection][0] as Range|undefined
  if(!hit)return
  const rect=hit.getBoundingClientRect(),viewport=document.querySelector('.thread')!.getBoundingClientRect()
  return {text:hit.toString(),offset:hit.startOffset,visible:rect.top>=viewport.top&&rect.bottom<=viewport.bottom}
})

test('会话搜索逐处定位重复短语，可筛选作者、反向切换，Esc 恢复原文位置和草稿',async({page})=>{
  await setup(page)
  const contents='同一版交付检查完成后，保留本段文字。'
  await editor(page).fill(contents)
  const thread=page.locator('.thread')
  await thread.evaluate(el=>{el.scrollTop=3865})
  await page.keyboard.press('Control+f')
  await search(page).fill('锚点')
  await expect(page.locator('.thread-find')).toContainText('1 / 3')
  await expect.poll(()=>match(page)).toEqual({text:'锚点',offset:second.indexOf('锚点'),visible:true})
  await search(page).press('Shift+Enter')
  await expect.poll(()=>match(page)).toEqual({text:'锚点',offset:first.lastIndexOf('锚点'),visible:true})
  await button(page,'搜索消息类型').click()
  await page.getByRole('menuitemradio',{name:'我的消息'}).click()
  await expect(page.locator('.thread-find')).toContainText('1 / 2')
  await search(page).press('Enter')
  await expect.poll(()=>match(page)).toEqual({text:'锚点',offset:first.lastIndexOf('锚点'),visible:true})
  await search(page).click({button:'right'})
  await expect(page.getByRole('menu')).toHaveCount(0)
  await search(page).press('Escape')
  await expect(search(page)).toHaveCount(0)
  await expect.poll(()=>thread.evaluate(el=>el.scrollTop)).toBe(3865)
  await expect(editor(page)).toHaveValue(contents)
  await button(page,'回到最新').click()
  await expect(page.locator('.turn').last()).toBeInViewport()
})

test('缩小分栏后保留高亮位置，多行输入框随折行增长，搜索词不会进入页面历史',async({page})=>{
  await setup(page)
  await editor(page).fill('请保留右侧会话栏，我们换一版更紧凑的设计，再看一遍阅读位置。')
  await button(page,'搜索本会话').click()
  await search(page).fill('锚点')
  for(const width of [1440,390,320,1200]) {
    await page.setViewportSize({width,height:width===320?680:844})
    await expect.poll(()=>match(page)).toMatchObject({visible:true,text:'锚点'})
    await expect.poll(()=>editor(page).evaluate(el=>el.scrollHeight-el.clientHeight)).toBeLessThanOrEqual(2)
    expect(await page.locator('.thread-find').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  }
  await search(page).fill('独有词不写入页面历史')
  await expect(page.locator('.thread-find')).toContainText('无结果')
  await expect(page).toHaveURL(/#session\/voice$/)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('独有词不写入页面历史')
})

test('右键引用同一句中第二段文字，刷新后从已发消息定位原段并返回',async({page})=>{
  await setup(page)
  const source=page.getByText(first,{exact:true})
  await source.evaluate(el=>{
    const start=el.textContent!.lastIndexOf('锚点')
    const range=document.createRange()
    range.setStart(el.firstChild!,start)
    range.setEnd(el.firstChild!,start+2)
    const sel=window.getSelection()!
    sel.removeAllRanges();sel.addRange(range)
    el.dispatchEvent(new MouseEvent('contextmenu',{button:2,cancelable:true,bubbles:true,clientX:340,clientY:260}))
  })
  await page.getByRole('menuitem',{name:'引用消息'}).click()
  await expect(page.locator('.ref-line')).toContainText('会话 / 锚点')
  await editor(page).fill('请调整第二个位置')
  await button(page,'发送需求').click()
  await page.reload()
  const last=page.locator('.turn').last()
  await last.getByRole('button',{name:'定位引用来源'}).click()
  await expect.poll(()=>match(page)).toEqual({text:'锚点',offset:first.lastIndexOf('锚点'),visible:true})
  await button(page,'返回原位置').click()
  await expect(last).toBeInViewport()
})

test('重复搜索同一会话，从需求列表和全局搜索再次跳入，优先显示新消息且不覆盖草稿',async({page})=>{
  await setup(page)
  await editor(page).fill('待修改内容')
  await button(page,'需求').click()
  for(let i=0;i<2;i++){
    await page.keyboard.press('Control+k')
    const field=page.getByLabel('搜索内容')
    await field.fill('回声通讯 锚点')
    const rows=page.locator('.search-results button')
    await expect(rows.first()).toContainText(second)
    await expect(rows.nth(1)).toContainText(first)
    await field.press('Enter')
    await expect(page.getByText(second,{exact:true})).toBeInViewport()
    await expect(editor(page)).toHaveValue('待修改内容')
    await button(page,'回到最新').click()
  }
})

test('切换预览后点击段落引用，回到原标签准确定位，不触发原控件',async({page})=>{
  await page.goto(base+'#session/harbor')
  await page.locator('.artifact-link').first().click()
  await button(page,'引用预览').click()
  await page.locator('.reading h3').first().click()
  await page.locator('.artifact-link').last().click()
  await expect(page.locator('.reading h2')).toHaveText('第二卷大纲初稿')
  await button(page,'定位引用来源').click()
  await expect(page.locator('.reading h2')).toHaveText('守塔人小传')
  await expect(page.locator('[data-source-flash]')).toHaveText('入职')
  await expect(page.locator('[data-source-flash]')).toBeInViewport()
})

test('百轮带执行记录的会话跨越屏外内容，查找和切页仍能定位到同一轮',async({page})=>{
  await page.goto(base+'#session/voice')
  await page.evaluate(()=>{
    const voice=Array.from({length:120},(_,n)=>{
      const id='review-'+n,key='message-'+n,title='复查通话记录 '+n
      return {id:key,body:title,runId:id,execution:{
        id,title,project:'回声通讯',projectId:'echo',sessionId:'voice',workflow:'全栈开发',workflowId:'fullstack',
        source:{sessionId:'voice',messageId:key,attachmentIds:[]},status:'running',elapsed:0,submittedAt:Date.now()-(120-n)*60000,
        workers:[{id:id+'-root',name:'主控',task:title,action:'交付',instruction:title,state:'running',glyph:'control'}],
        sample:{request:title,artifactTitle:'记录 '+n,reply:'已复查第 '+n+' 轮。',paragraphs:[{title:'复查范围',text:title}]},
      }}
    })
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({voice}))
  })
  await page.reload()
  const target=page.getByText('已复查第 8 轮。',{exact:true})
  await expect(page.locator('.turn').last()).toBeInViewport()
  await button(page,'搜索本会话').click()
  await search(page).fill('已复查第 8 轮')
  await expect(target).toBeInViewport()
  await button(page,'关闭会话搜索').click()
  await button(page,'需求').click()
  await button(page,'对话').click()
  await expect(target).toBeInViewport()
  await button(page,'会话中的运行记录').click()
  await page.getByLabel('查找运行或编号').fill('review-108')
  await page.getByRole('menuitemradio').click()
  await expect(page.getByText('已复查第 108 轮。',{exact:true})).toBeInViewport()
})

test('亮暗主题下定位通话按钮保留原有底色、图标对比度和通话状态',async({page})=>{
  await page.goto(base+'#session/voice')
  const control=button(page,'挂断')
  const colors=()=>control.evaluate(el=>{
    const css=getComputedStyle(el)
    return [css.backgroundColor,css.color,css.borderRadius]
  })
  for(const theme of ['light','dark']) {
    if(theme==='dark')await button(page,'切换深色').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme)
    const before=await colors()
    await button(page,'引用预览').click()
    await control.click()
    await button(page,'定位引用来源').click()
    await expect(control).toHaveAttribute('data-source-flash','')
    expect(await colors()).toEqual(before)
    await expect(page.locator('.voice-bar')).toContainText('通话中')
    await button(page,'取消引用').click()
  }
})

test('会话内匹配 Worker 产物后由用户打开，查找过程中不替换交付预览',async({page})=>{
  await page.goto(base+'#session/voice')
  await editor(page).fill('保留原讨论')
  await button(page,'搜索本会话').click()
  await search(page).fill('实现通话面板.md')
  await expect(page.locator('.thread-output')).toContainText('Worker 产物')
  await expect(button(page,'挂断')).toBeVisible()
  await button(page,'预览匹配文件 实现通话面板.md').click()
  await expect(page.locator('.file-report')).toContainText('通话面板已接入')
  await expect(editor(page)).toHaveValue('保留原讨论')
})
