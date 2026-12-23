import { expect, test, type Locator, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const session=(process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href)+'#session/voice'
const button=(el:Page|Locator,name:string)=>el.getByRole('button',{name,exact:true})
const locate=(page:Page,sent=false)=>button(page.locator(sent?'.user-says':'.compose-box .ref-line'),'定位引用来源').last()

async function attachment(page:Page,name:string,mimeType:string,buffer:Buffer) {
  await page.goto(session)
  const composer=page.locator('.compose-box')
  await composer.locator('input[type=file]').setInputFiles({name,mimeType,buffer})
  await button(composer,'预览 '+name).click()
}

async function selectLast(page:Page,body:Locator,text:string) {
  await body.evaluate((el,text)=>{
    const node=el.firstChild!
    const offset=node.textContent!.lastIndexOf(text)
    const range=document.createRange()
    range.setStart(node,offset)
    range.setEnd(node,offset+text.length)
    const selection=window.getSelection()!
    selection.removeAllRanges()
    selection.addRange(range)
  },text)
  await button(page,'引用所选文字').click()
}

async function checkRange(body:Locator,text:string) {
  await expect.poll(()=>body.evaluate(el=>{
    const highlight=CSS.highlights.get('file-source')
    const range=highlight&&[...highlight].find(r=>el.contains(r.startContainer)) as Range|undefined
    if(!range)return null
    const rect=range.getBoundingClientRect()
    const box=el.getBoundingClientRect()
    return {text:range.toString(),visible:rect.top>=box.top&&rect.bottom<=box.bottom,
      offset:range.startOffset}
  })).toEqual({text,visible:true,offset:await body.evaluate((el,text)=>el.textContent!.lastIndexOf(text),text)})
}

test('草稿和已发消息均能跳回长附件中第二处同文，重复定位会重新滚动',async({page})=>{
  const phrase='核对所有未读消息'
  const source=phrase+'\r\n'+'修改前的记录\r\n'.repeat(230)+phrase+'\r\n'+'后续记录\r\n'.repeat(70)
  await attachment(page,'记录.txt','text/plain',Buffer.from(source))
  const body=page.locator('.file-plain')
  await selectLast(page,body,phrase)
  await locate(page).click()
  await checkRange(body,phrase)
  await body.evaluate(el=>el.scrollTop=0)
  await locate(page).click()
  await checkRange(body,phrase)
  await page.getByRole('textbox',{name:'会话输入框'}).fill('请核验这一处')
  await button(page,'发送需求').click()
  await expect(locate(page,true)).toBeVisible()
  await page.reload()
  await locate(page,true).click()
  await checkRange(body,phrase)
})

test('简报标题引用按原文坐标定位，切到 Markdown 原文仍标出同一段',async({page})=>{
  await page.goto(session)
  await button(page,'会话文件').click()
  await button(page,'预览 需求简报.md').click()
  const heading=page.locator('.file-report h2').first()
  const text=await heading.innerText()
  await selectLast(page,heading,text)
  await locate(page).click()
  await checkRange(heading,text)
  await button(page,'查看 Markdown 原文').click()
  await expect.poll(()=>page.evaluate(()=>[...CSS.highlights.get('file-source')??[]].map(range=>range.toString()))).toEqual([text])
})

test('拾取静态网页同名元素后从原文返回正确位置，仍然拦截脚本和外联',async({page})=>{
  const requests:string[]=[]
  await page.route('https://outside.invalid/**',route=>{requests.push(route.request().url());return route.abort()})
  const source='<button>保存</button><div style="height:1600px"></div><button onclick="parent.document.body.remove()">保存</button>'
    +'<script>parent.document.body.remove()</script><img src="https://outside.invalid/cover"><div style="height:900px"></div>'
  await attachment(page,'示例.html','text/html',Buffer.from(source))
  await button(page,'网页预览').click()
  await button(page,'选取元素').click()
  const frame=page.frameLocator('iframe[title="静态网页预览"]')
  const target=frame.getByRole('button',{name:'保存'}).last()
  await target.click()
  await button(page,'查看原文').click()
  await locate(page).click()
  await expect(target).toBeInViewport()
  await expect(target).toHaveCSS('outline-style','solid')
  await expect(frame.getByRole('button').first()).not.toBeInViewport()
  await expect(frame.locator('script,[onclick],img[src]')).toHaveCount(0)
  expect(requests).toEqual([])
})

test('PDF 引用恢复到实际第二页并回到页首',async({page})=>{
  await page.setContent('<p>First</p><p style="break-before:page">Second</p>')
  const bytes=await page.pdf()
  await attachment(page,'校样.pdf','application/pdf',bytes)
  const canvas=page.locator('.pdf-surface canvas')
  await button(page,'下一页').click()
  await expect(canvas).toHaveAttribute('aria-label','PDF 第 2 页')
  await expect(page.locator('.pdf-surface [role=status]')).toHaveCount(0)
  await canvas.click({button:'right'})
  await page.getByRole('menuitem',{name:'引用当前页'}).click()
  await button(page,'上一页').click()
  await expect(canvas).toHaveAttribute('aria-label','PDF 第 1 页')
  await locate(page).click()
  await expect(canvas).toHaveAttribute('aria-label','PDF 第 2 页')
  await expect(page.locator('.pdf-surface [role=status]')).toHaveCount(0)
  expect(await page.locator('.pdf-surface').evaluate(el=>el.scrollTop)).toBe(0)
})

test('失效的引用坐标和文件标识会明确报错，不回退到相同文本或同名文件',async({page})=>{
  await page.goto(session)
  await button(page,'会话文件').click()
  await button(page,'预览 需求简报.md').click()
  const heading=page.locator('.file-report h2').first()
  await selectLast(page,heading,await heading.innerText())
  await button(page,'关闭文件预览').click()
  async function stale(change:Record<string,unknown>) {
    await page.evaluate(change=>{
      const key='workbench.v1.draft.voice'
      const draft=JSON.parse(localStorage.getItem(key)!)
      Object.assign(draft.referenceOrigin,change)
      localStorage.setItem(key,JSON.stringify(draft))
    },change)
    await page.reload()
    await locate(page).click()
  }
  await stale({offset:9999999})
  await expect(page.locator('.file-viewer .file-note')).toContainText('无法定位引用原文')
  expect(await page.evaluate(()=>CSS.highlights.has('file-source'))).toBe(false)
  await button(page,'关闭文件预览').click()
  await stale({fileId:'missing-brief'})
  await expect(page.getByText(/找不到原文件/)).toBeVisible()
  await expect(page.locator('.file-viewer')).toHaveCount(0)
})
