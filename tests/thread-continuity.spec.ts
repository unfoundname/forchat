import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const input=(p:Page)=>p.getByRole('textbox',{name:'会话输入框',exact:true})
const fileName='会话归档样本.bin'
const original='第五条校对原话'
const reply='第九条专属答复'

async function history(page:Page,home=false) {
  await page.goto(base+'#session/voice')
  // Use the real attachment store, then surround this message with a long discussion.
  await page.getByLabel('选择附件',{exact:true}).setInputFiles({
    name:fileName,mimeType:'application/octet-stream',buffer:Buffer.from([1,2,3,4]),
  })
  await expect(button(page,'移除 '+fileName)).toBeVisible()
  await button(page,'发送需求').click()
  await expect(page.locator('.turn .sample-answer')).toBeVisible()
  await page.evaluate(({original,reply})=>{
    const key='workbench.v1.feedback'
    const fileMessage=JSON.parse(localStorage.getItem(key)!).voice[0]
    const voice=Array.from({length:160},(_,i)=>i===6?fileMessage:{
      id:'history-'+i,created:Date.now()-(160-i)*1000,
      body:i===4?original:'第 '+(i+1)+' 条讨论，保留输入内容、阅读位置和文件来源。',
      answer:i===8?reply:'第 '+(i+1)+' 条回复，已记录。',
    })
    localStorage.setItem(key,JSON.stringify({voice}))
  },{original,reply})
  await page.reload()
  await expect(page.locator('.thread')).toBeVisible()
  if(home)await button(page,'全局调度').click()
}

for(const term of [original,reply,fileName]){
  test('全局搜索精确定位历史会话中的'+term,async({page})=>{
    await history(page,true)
    await button(page,'搜索').click()
    const field=page.getByLabel('搜索内容')
    await field.fill(term)
    await expect(page.locator('.search-results button').first()).toBeVisible()
    await field.press('Enter')
    await expect(page).toHaveURL(/#session\/voice/)
    const target=term===fileName?page.locator('.thread').getByRole('button',{name:'预览 '+fileName,exact:true})
      :page.locator('.thread').getByText(term,{exact:true})
    await expect(target).toBeInViewport()
  })
}

test('未产生运行的本机附件也能从会话文件定位到最初消息',async({page})=>{
  await history(page)
  await button(page,'会话文件').click()
  await page.getByLabel('搜索会话文件').fill(fileName)
  await button(page,'定位来源 '+fileName).click()
  await expect(page.locator('.thread').getByRole('button',{name:'预览 '+fileName,exact:true})).toBeInViewport()
})

test('阅读历史时切换需求与文件、接收其他窗口的新消息，保留读到的原话和草稿',async({page,context})=>{
  await history(page)
  const target=page.locator('.thread').getByText(original,{exact:true})
  await input(page).fill('还没说完的修改意见')
  await target.evaluate(el=>el.scrollIntoView({block:'center'}))
  const offset=()=>target.evaluate(el=>el.getBoundingClientRect().top-el.closest('.thread')!.getBoundingClientRect().top)
  const before=await offset()
  await button(page,'需求').click()
  await button(page,'对话').click()
  await expect.poll(async()=>Math.abs(await offset()-before)).toBeLessThan(3)
  await button(page,'会话文件').click()
  await button(page,'会话文件').click()
  await expect.poll(async()=>Math.abs(await offset()-before)).toBeLessThan(3)
  const other=await context.newPage()
  await other.goto(base+'#session/voice')
  await other.evaluate(()=>{
    const key='workbench.v1.feedback'
    const data=JSON.parse(localStorage.getItem(key)!)
    data.voice.push({id:'added-elsewhere',body:'窗口补充消息',answer:'已收到',created:Date.now()})
    localStorage.setItem(key,JSON.stringify(data))
  })
  await expect(page.locator('.thread')).toContainText('窗口补充消息')
  await expect.poll(async()=>Math.abs(await offset()-before)).toBeLessThan(3)
  await expect(input(page)).toHaveValue('还没说完的修改意见')
})

test('引用旧稿元素后切到另一标签，发送时仍对应原交付',async({page})=>{
  await page.clock.install()
  await page.goto(base+'#session/unread')
  await input(page).fill('给联系人增加备注名')
  await button(page,'发送需求').click()
  await page.clock.fastForward(45000)
  await button(page,'引用预览').click()
  await button(page,'标为已读').click()
  await page.locator('.turn .artifact-link').last().click()
  await expect(page.locator('.reading h2')).toContainText('联系人')
  await expect(page.locator('.ref-line')).toContainText('标为已读按钮')
  await input(page).fill('请把引用的按钮放大一点')
  await button(page,'发送需求').click()
  const sent=await page.evaluate(()=>JSON.parse(localStorage.getItem('workbench.v1.feedback')!).unread.at(-1))
  expect(sent.reference).toContain('标为已读按钮')
  expect(sent.execution.revisionOf).toBe('unread')
  await expect(page.locator('.run-summary').first()).toContainText('已反馈')
})
