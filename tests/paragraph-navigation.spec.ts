import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const editor=(page:Page)=>page.getByLabel('版本修改要求')
const active=(page:Page)=>page.locator('.dm-head[aria-pressed=true]')
const focus=(page:Page)=>page.locator('.dm-cell[data-run-id="notice-2"] .dm-edit[data-current]')
const original='记住最后确认的位置，继续上传前先核对原文件。'
async function load(page:Page,columns=2,narrow=false) {
  await page.setViewportSize(narrow?{width:340,height:748}:{width:1366,height:860})
  await page.goto(base)
  await page.evaluate(({columns,narrow,original})=>{
    const sources=Array.from({length:columns},(_,n)=>{
      const id='notice-'+(n+1)
      const shared='编辑批注后，将笔记与对应的原文位置一同保存。'.repeat(170)
      const paragraphs=[
        {title:'编辑顺序',text:'恢复后保存三十天，默认保存三十天。'},
        {title:'编辑顺序',text:'最近'+(n?'两':'五')+'分钟内填写的批注。'+shared+
          '归档期限为'+(n?'三十':'七')+'天。'+shared+'导出格式为'+(n?'纯文本':'图片')+'。'},
        ...n?[]:[{title:'断点续传',text:original}],
        {title:'审核',text:'请确认意见。请确认意见。'},
      ]
      const title='修订第 '+(n+1)+' 版'
      const run={id,title,project:'研究笔记',projectId:'notes',sessionId:'sources',requestId:id,revisionOf:n?'notice-'+n:undefined,
        workflowId:'literature',workflow:'文献整理',elapsed:0,status:'running',submittedAt:Date.now()-500000+n*60000,
        sample:{request:title,reply:'已交付',artifactTitle:'批注规范 '+(n+1),paragraphs},
        workers:[{id:id+'-root',task:'校对',name:'主控',instruction:'校核段落',state:'running',action:'校对',glyph:'control'}]}
      return {id,runId:id,execution:run,body:title}
    })
    localStorage.setItem('workbench.v1.appearance',JSON.stringify({theme:narrow?'dark':'light'}))
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({sources}))
  },{columns,narrow,original})
  await page.goto(base+'#project/notes?section=artifacts&compare='+Array.from({length:columns},(_,n)=>'notice-'+(n+1)).join(','))
  await page.reload()
  await expect(page.locator('.dm-head')).toHaveCount(columns)
}
const highlighted=(page:Page)=>page.evaluate(()=>[...CSS.highlights.get('file-source')??[]].map(r=>r.toString()))
const sent=(page:Page)=>page.evaluate(()=>JSON.parse(localStorage.getItem('workbench.v1.feedback')!).sources.at(-1))

test('长段中多处独立修改分别跳转，正文中的相同短语定位到实际一处，交换列不改变来源',async({page})=>{
  await load(page)
  await expect(page.locator('.dm-finder')).toContainText('4 项差异')
  await button(page,'下一处差异').click()
  for(const term of ['两','三十','纯文本']){
    await expect(focus(page)).toHaveText(term)
    await expect(focus(page)).toBeInViewport()
    await page.keyboard.press('F7')
  }
  await expect(page.locator('.dm-passage')).toContainText('移除')
  await page.keyboard.press('Shift+F7')
  await page.keyboard.press('Shift+F7')
  await expect(focus(page)).toHaveText('三十')
  const piece=page.locator('.dm-fragment-line[data-run-id="notice-2"] mark')
  await piece.evaluate(el=>window.getSelection()!.selectAllChildren(el))
  await button(page,'引用 V2 改动').click()
  await editor(page).fill('保持现有的归档周期')
  await button(page,'交换前两版').click()
  await button(page,'定位对照引用').click()
  await expect.poll(()=>highlighted(page)).toEqual(['三十'])
  await expect.poll(()=>page.locator('.file-report').evaluate(el=>el.scrollTop)).toBeGreaterThan(800)
  await button(page,'发送版本反馈').click()
  const feedback=await sent(page)
  expect(feedback.execution.revisionOf).toBe('notice-2')
  expect(feedback.referenceOrigin.fileId).toBe('notice-2-delivery')
  expect(feedback.referenceOrigin.offset).toBeGreaterThan(3000)
  expect(feedback.referenceText).toBe('三十')
})

test('整段删除可将反馈提给移除段落的版本，点击来源精确打开上版正文',async({page})=>{
  await load(page)
  await page.keyboard.press('Shift+F7')
  await button(page,'向 V2 反馈删除').click()
  await expect(page.locator('.dr-quote')).toContainText('原文见 V1')
  await editor(page).fill('请恢复这段说明')
  await button(page,'交换前两版').click()
  await button(page,'发送版本反馈').click()
  const feedback=await sent(page)
  expect(feedback.execution.revisionOf).toBe('notice-2')
  expect(feedback.referenceOrigin.runId).toBe('notice-1')
  expect(feedback.execution.workers[0].instruction).toContain(original)
  await button(page,'查看新需求').click()
  await page.locator('.turn').last().getByRole('button',{name:'定位引用来源'}).click()
  await expect.poll(()=>highlighted(page)).toEqual([original])
  await expect(page.locator('.file-report')).toContainText('批注规范 1')
})

test('窄屏跨三列找差异不切换反馈对象，整段内重复匹配逐个定位',async({page})=>{
  await load(page,3,true)
  await editor(page).fill('只属于第三版')
  await button(page,'下一处差异').click()
  await page.keyboard.press('F7')
  await expect(page.locator('.dm-passage')).toContainText('三十')
  await expect(active(page)).toHaveAttribute('data-run-id','notice-3')
  await expect(editor(page)).toHaveValue('只属于第三版')
  await button(page,'查看 V2').click()
  await expect(active(page)).toHaveAttribute('data-run-id','notice-2')
  await expect(editor(page)).toHaveValue('')
  await expect(focus(page)).toBeInViewport()
  await button(page,'搜索交付内容').click()
  const query=page.getByLabel('查找章节或正文')
  await query.fill('请确认意见')
  await expect(page.locator('.dm-finder')).toContainText('6 项匹配')
  await query.press('Enter')
  await query.press('Enter')
  await query.press('Enter')
  const current=page.locator('.dm-cell[data-active=true] .dm-match[data-current]')
  await expect(current).toBeInViewport()
  await expect(current).toHaveText('请确认意见')
  await query.press('Enter')
  expect(await current.evaluate(el=>el.previousElementSibling?.tagName)).toBe('MARK')
  await query.press('Escape')
  await button(page,'下一份交付').click()
  await expect(editor(page)).toHaveValue('只属于第三版')
  expect(await page.locator('.dr-toolbar').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
})
