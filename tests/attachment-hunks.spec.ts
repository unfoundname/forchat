import { expect, test, type Page } from 'playwright/test'
import { textHunks } from '../src/project/textHunks'
import { openEvidence } from './helpers/evidenceFixtures'

function changes(a:string,b:string) {
  const result=textHunks(a,b)
  let x=0,y=0
  for(const h of result) {
    expect(a.slice(x,h.aStart)).toBe(b.slice(y,h.bStart))
    expect(h.aStart).toBeGreaterThanOrEqual(x)
    expect(h.bStart).toBeGreaterThanOrEqual(y)
    x=h.aEnd
    y=h.bEnd
  }
  expect(a.slice(x)).toBe(b.slice(y))
  return result.map(h=>[a.slice(h.aStart,h.aEnd),b.slice(h.bStart,h.bEnd)])
}

test('原文区间保持 UTF-16，完整换行与中文扩展字不会从中切开',()=>{
  expect(changes('A\r\nB\rC\nD','A\nB\nC\r\nD')).toEqual([['\r\n','\n'],['\r','\n'],['\n','\r\n']])
  expect(changes('开头𠀀保留内容𠀁结尾','开头𠀂保留内容𠀃结尾')).toEqual([['𠀀','𠀂'],['𠀁','𠀃']])
  expect(changes('','空白\n')).toEqual([['','空白\n']])
  expect(changes('完整删除','')).toEqual([['完整删除','']])
  expect(changes('相同','相同')).toEqual([])
  expect(textHunks('重复\r\n'.repeat(1200),'重复\n'.repeat(1200))).toHaveLength(1200)
  expect(changes('末尾\n标题\n正文\n总结\n','标题\n正文\n总结\n末尾\n')).toEqual([['末尾\n',''],['','末尾\n']])
  const common='文'.repeat(500000)
  expect(textHunks('甲'+common+'乙'+common+'丙','第一'+common+'第二'+common+'第三'))
    .toEqual([0,1,2].map(i=>({aStart:i*500001,aEnd:i*500001+1,bStart:i*500002,bEnd:i*500002+2})))
  expect(textHunks('灰'.repeat(200000),'蓝'.repeat(200000))).toEqual([{aStart:0,aEnd:200000,bStart:0,bEnd:200000}])
})

async function openPair(page:Page,left:string,right:string) {
  await openEvidence(page,[left,right].map(text=>[{name:'协作清单.txt',text}]))
  const root=page.locator('.dm-cell[data-field="本轮输入"][data-run-id="evidence-2"] .dm-file-diff')
  await root.getByText('查看首处差异').click()
  await expect(root.locator('.dm-fragment')).toHaveCount(2)
  return root
}

test('同一附件新增、删除、修改按原始行号导航，右键与键盘均可回到首尾',async({page})=>{
  await page.setViewportSize({width:1320,height:880})
  const diff=await openPair(page,'开头\n标题是旧\n第一段\n第二段\n结语','开头\n标题是新\n新增部分\n第一段\n结语')
  const parts=diff.locator('.dm-fragment')
  const next=diff.getByRole('button',{name:'下一处附件差异'})
  await expect(diff.getByRole('status')).toHaveText('1 / 3')
  await expect(parts.locator('mark')).toHaveText(['旧','新'])
  await next.click()
  await expect(diff.getByRole('status')).toHaveText('2 / 3')
  await expect(diff).toContainText('新增 · 第 3 行')
  await expect(parts.first().locator('mark')).toHaveAttribute('data-marker','插入点')
  expect(await parts.last().locator('mark').textContent()).toBe('新增部分\n')
  await next.press('End')
  await expect(diff.getByRole('status')).toHaveText('3 / 3')
  await expect(parts.first()).toContainText('第 4 行')
  await expect(parts.last().locator('mark')).toHaveAttribute('data-marker','已删除')
  await expect(parts.last()).toContainText('第 5 行前')
  expect(await parts.first().locator('mark').textContent()).toBe('第二段\n')
  await next.click({button:'right'})
  await page.getByRole('menuitem',{name:'跳到首处差异'}).click()
  await expect(parts.locator('mark')).toHaveText(['旧','新'])
  await diff.getByRole('button',{name:'上一处附件差异'}).click()
  await expect(diff.getByRole('status')).toHaveText('3 / 3')
  await expect(diff).toBeInViewport()
  await page.screenshot({path:test.info().outputPath('attachment-deletion.png')})
  await next.press('Escape')
  await expect(parts).toHaveCount(0)
})

test('窄屏深色在长段末处引用同名同字，返回会话命中正确版本、位置和选区',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await page.addInitScript(()=>localStorage.setItem('workbench.v1.appearance',JSON.stringify({theme:'dark'})))
  const filler='完整核对'.repeat(3000)
  const old='独立首行\r\n旧色'+filler+'𠀀'+filler+'按钮灰色。'
  const changed='独立首行\r\n新色'+filler+'𠀁'+filler+'按钮新色。'
  const diff=await openPair(page,old,changed)
  const next=diff.getByRole('button',{name:'下一处附件差异'})
  await next.click()
  await expect(diff.locator('mark')).toHaveText(['𠀀','𠀁'])
  await next.press('ArrowRight')
  await expect(diff.getByRole('status')).toHaveText('3 / 3')
  await expect(diff.locator('mark')).toHaveText(['灰','新'])
  const target=diff.locator('.dm-fragment').last()
  await expect(target).toBeInViewport()
  expect(await page.locator('.workspace').evaluate(node=>node.scrollWidth-node.clientWidth)).toBeLessThanOrEqual(1)
  await page.screenshot({path:test.info().outputPath('attachment-long-mobile.png')})
  await target.locator('mark').evaluate(node=>window.getSelection()!.selectAllChildren(node))
  await target.getByRole('button',{name:/引用 V/}).click()
  await expect(page.locator('.dr-quote')).toContainText('第 2 行')
  await page.getByLabel('版本修改要求').fill('请保留这里')
  await page.getByRole('button',{name:'交换前两版'}).click()
  await page.getByRole('button',{name:'发送版本反馈'}).click()
  await page.getByRole('button',{name:'查看新需求'}).click()
  const sent=await page.evaluate(()=>JSON.parse(localStorage.getItem('workbench.v1.feedback')!).sources.at(-1))
  expect(sent.referenceText).toBe('新')
  expect(sent.referenceOrigin).toEqual({kind:'file',fileId:'a-test-2-0',runId:'evidence-2',offset:changed.lastIndexOf('新')})
  expect(JSON.stringify(sent)).not.toContain('完整核对')
  await page.getByRole('button',{name:'定位引用来源'}).click()
  await expect.poll(()=>page.evaluate(()=>Array.from(CSS.highlights.get('file-source')??[],r=>r.startOffset))).toContain(changed.lastIndexOf('新'))
})

test('同一批混合换行改动分别显示 CRLF、LF、CR',async({page})=>{
  const diff=await openPair(page,'A\r\nB\rC\nD','A\nB\nC\r\nD')
  const next=diff.getByRole('button',{name:'下一处附件差异'})
  for(const [i,[a,b]] of [['CRLF','LF'],['CR','LF'],['LF','CRLF']].entries()) {
    await expect(diff.getByRole('status')).toHaveText((i+1)+' / 3')
    await expect(diff.locator('mark').first()).toHaveAttribute('data-marker',a)
    await expect(diff.locator('mark').last()).toHaveAttribute('data-marker',b)
    await expect(diff.locator('.dm-fragment').first()).toContainText('第 '+(i+1)+' 行')
    await next.click()
  }
})
