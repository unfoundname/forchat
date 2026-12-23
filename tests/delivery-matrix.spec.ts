import { expect,test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs } from '../src/data/runs'
import { sampleOf } from '../src/data/sessionSamples'
import { runFiles } from '../src/files/runFiles'
import { deliveryRows } from '../src/project/deliveryRows'
import type { Version } from '../src/project/versionModel'

const url=(process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href)+'#project/notes?section=artifacts&compare=sources-v1%2Csources'
const version=(id:string,i:number):Version=>{
  const run=runs.find(item=>item.id===id)!
  return {run,session:{id:'sources',title:'研究笔记',runIds:['sources-v1','sources'],project:run.project},order:i+1,version:i+1,root:'sources-v1'}
}
const data={accepted:[],inbox:{},filesFor:(id:string)=>runFiles(runs.find(item=>item.id===id)!)}
const pair=['sources-v1','sources'].map(version)

test('交付对照支持不同版本的增删项、重复标题和四列，不混用交付文件',()=>{
  const [one,two]=pair
  const initial=sampleOf(one.run)
  const change={...two,run:{...two.run,id:'third',sample:{...initial,paragraphs:[initial.paragraphs[1],initial.paragraphs[1]]}}}
  const rows=deliveryRows([one,two,change,version('unread',3)],data,'content')
  expect(rows.find(r=>r.label==='冲突合并')?.changes).toEqual([undefined,'修改','移除','移除'])
  expect(rows.find(r=>r.label==='版本同步')?.changes[2]).toBeUndefined()
  expect(rows.find(r=>r.label==='版本同步 · 2')?.changes[2]).toBe('新增')
  expect(rows.find(r=>r.label==='本地存储')?.changes[1]).toBe('新增')
  expect(rows.find(r=>r.label==='交互预览')?.cells[3]?.prototype).toBe(true)
  const records=deliveryRows(pair,data,'evidence')
  expect(records.find(r=>r.label==='来源去重')?.changes.some(Boolean)).toBe(false)
  expect(records.find(r=>r.label==='交付文件')?.cells.map(c=>c?.files?.[0].runId)).toEqual(['sources-v1','sources'])
  expect(deliveryRows(pair,data,'requirements').find(r=>r.label==='验收条件')?.cells[1]?.text).toContain('本地存储')
})

test('同名章节等高显示，证据可只看变化，切换到窄屏能定位选定版本',async({page})=>{
  await page.goto(url)
  const matrix=page.locator('.delivery-matrix')
  const cell=(field:string)=>matrix.locator('[data-field="'+field+'"]')
  await expect(matrix.locator('.dm-head')).toHaveCount(2)
  await expect(cell('本地存储').last()).toHaveAttribute('data-change','新增')
  const y=await cell('版本同步').evaluateAll(els=>els.map(el=>el.getBoundingClientRect().top))
  expect(y[0]).toBe(y[1])
  await page.getByText('验收证据',{exact:true}).first().click()
  await expect(cell('来源去重')).toHaveCount(2)
  await expect(cell('章节复核').last()).toContainText('三个主题')
  await page.getByText('只看变化',{exact:true}).first().click()
  await expect(cell('来源去重')).toHaveCount(0)
  await expect(cell('章节复核')).toHaveCount(2)
  await page.setViewportSize({width:390,height:844})
  const first=matrix.locator('.dm-head').first()
  const last=matrix.locator('.dm-head').last()
  await first.click()
  await expect(first).toHaveAttribute('aria-pressed','true')
  await page.getByRole('button',{name:'下一份交付',exact:true}).click()
  await expect(last).toHaveAttribute('aria-pressed','true')
  await expect(last).toBeInViewport()
  await expect.poll(()=>matrix.locator('.dm-scroll').evaluate(el=>Math.abs(el.scrollLeft-el.clientWidth))).toBeLessThanOrEqual(1)
  await matrix.locator('.dm-scroll').evaluate(el=>{el.scrollLeft=0})
  await expect(first).toHaveAttribute('aria-pressed','true')
  const overflow=await page.locator('.workspace').evaluate(el=>el.scrollWidth-el.clientWidth)
  expect(overflow).toBeLessThanOrEqual(1)
})
