import {expect,test} from 'playwright/test'
import {pathToFileURL} from 'node:url'
import {deliveryRows} from '../src/project/deliveryRows'
import {alignSections} from '../src/project/deliveryAlignment'
import {runs} from '../src/data/runs'
import {sampleOf} from '../src/data/sessionSamples'
import type {Version} from '../src/project/versionModel'

type Doc={title:string;text:string}[]
const base=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
const old:Doc=[
  {title:'引言',text:'先阅读两封信'},
  {title:'回复',text:'星期一在灯塔见面。'},
  {title:'来信',text:'没有潮汐表'},
  {title:'回复',text:'星期二改走北门。'},
  {title:'落款',text:'码头管理员'},
  {title:'附录',text:'地图'},
]
const added:Doc=[{title:'时间表',text:'提前一天'},{title:'回复',text:'周日仍在海上。'}]
const next:Doc=[old[0],...added,...old.slice(1)]

function version(id:string,paragraphs:Doc,i:number):Version {
  const run=runs.find(r=>r.id==='sources')!
  return {
    run:{...run,id,title:id,sample:{...sampleOf(run),paragraphs}},
    session:{id:'sources',title:'研究笔记',project:'研究笔记',runIds:[id]},
    order:i+1,version:i+1,root:'source',
  }
}
const store={inbox:{},accepted:[],filesFor:()=>[]}
const compare=(...docs:Doc[])=>deliveryRows(docs.map((p,i)=>version('draft-'+i,p,i)),store,'content')

test('正文中间插入新小节与同名回复，不将后续章节错报成修改；交换后只标移除',()=>{
  for(const docs of [[old,next],[next,old]]) {
    const rows=compare(...docs)
    expect(rows.map(row=>row.label)).toEqual(['引言','时间表','回复','回复 · 2','来信','回复 · 3','落款','附录'])
    const change=docs[0]===old?'新增':'移除'
    expect(rows.map(r=>r.changes[1]).filter(Boolean)).toEqual([change,change])
    expect(rows.filter(r=>r.changes[1]).map(r=>r.label)).toEqual(['时间表','回复'])
    docs.forEach((doc,col)=>{
      const actual=rows.flatMap(row=>row.cells[col]??[])
      expect(actual).toEqual(doc.map(({text},paragraphIndex)=>({text,paragraphIndex})))
    })
  }
})

test('相同回复会跟随各自的提问，同一标题中的编辑不会吞掉相邻的新增回复',()=>{
  const reply={title:'回复',text:'收到'}
  const first=[old[0],reply,old[2],reply,old[4]]
  const second=[old[0],reply,{title:'问题',text:'先去哪里？'},reply,old[2],reply,old[4]]
  const rows=compare(first,second)
  expect(rows.filter(r=>r.changes[1]).map(r=>r.label)).toEqual(['问题','回复 · 2'])
  expect(rows.find(r=>r.label==='回复 · 3')?.cells.map(c=>c?.paragraphIndex)).toEqual([3,5])
  const edited=compare([old[0],old[1],old[3]],[old[0],added[1],{...old[1],text:'星期一在船厂见面。'},old[3]])
  expect(edited.map(row=>row.changes[1])).toEqual([undefined,'新增','修改',undefined])
})

test('四份交付以每列原始下标回跳，交换候选列顺序不改任何对应关系',()=>{
  const v3=[...old.slice(0,4),{title:'回复',text:'第三封'},...old.slice(4)]
  const v4=next.map(p=>p===old[3]?{...p,text:'星期二改走南门。'}:p)
  const docs=[old,next,v3,v4]
  const versions=docs.map((doc,i)=>version('v'+i,doc,i))
  const expected=deliveryRows(versions,store,'content')
  for(const order of [[0,2,3,1],[0,3,1,2],[0,3,2,1]]) {
    const actual=deliveryRows(order.map(i=>versions[i]),store,'content')
    expect(actual.map(r=>r.label)).toEqual(expected.map(r=>r.label))
    actual.forEach((row,i)=>{
      expect(row.cells).toEqual(order.map(c=>expected[i].cells[c]))
      expect(row.changes).toEqual(order.map(c=>expected[i].changes[c]))
    })
  }
  for(const order of [[3,0,1,2],[1,0,2,3],[2,3,0,1]]) {
    const actual=deliveryRows(order.map(i=>versions[i]),store,'content')
    for(const [column,id] of order.entries()) {
      expect(actual.flatMap(row=>row.cells[column]?.paragraphIndex??[])).toEqual(docs[id].map((_,i)=>i))
    }
  }
})

test('长文和重复内容的对齐不依赖全量二次方表，也不丢失来源下标',()=>{
  const repeated=Array.from({length:12000},(_,i)=>({title:'回复',text:'内容'+(i%3)}))
  const inserted=[...repeated.slice(0,5000),{title:'新节',text:'新增'},...repeated.slice(5000)]
  const rows=alignSections([{id:'a',parts:repeated},{id:'b',parts:inserted}])
  expect(rows).toHaveLength(inserted.length)
  expect(rows.filter(r=>r.changes[1])).toHaveLength(1)
  expect(rows[5000].cells[1]?.paragraphIndex).toBe(5000)
  expect(rows.at(-1)?.cells.map(c=>c?.paragraphIndex)).toEqual([11999,12000])
  const front=alignSections([{id:'a',parts:repeated},{id:'b',parts:[repeated[1],...repeated]}])
  expect(front[0].changes[1]).toBe('新增')
  expect(front.slice(1).every((r,i)=>r.cells[1]?.paragraphIndex===i+1&&!r.changes[1])).toBe(true)
})

test('候选列同时包含其他版本的改写和基准原文时，优先对齐基准原文',()=>{
  const rewrite={title:'回复',text:'改写后的回复'}
  const rows=compare([old[1]],[rewrite,old[2],old[4]],[rewrite,old[1]])
  const original=rows.find(r=>r.cells[0]?.text===old[1].text)!
  expect(original.cells[2]?.paragraphIndex).toBe(1)
  expect(original.changes[2]).toBeUndefined()
  expect(rows.find(r=>r.cells[2]?.text===rewrite.text)?.changes[2]).toBe('新增')
})

test('开发站的交付对照按原位呈现新增段，F7 只定位真实差异',async({page})=>{
  await page.addInitScript(docs=>{
    const records=docs.map((paragraphs,i)=>{
      const id='align-'+i
      const run={id,project:'研究笔记',projectId:'notes',sessionId:'sources',requestId:id,title:'报告 '+id,
        workflowId:'literature',workflow:'文献整理',elapsed:0,status:'running',submittedAt:Date.now()-210000+i*60000,
        sample:{request:'核对原文',reply:'已交付',artifactTitle:'稿件 '+id,paragraphs},
        workers:[{id:id+'-root',task:'检查',name:'主控',instruction:'核对',state:'running',action:'检查',glyph:'control'}]}
      return {id,runId:id,body:'核对原文',execution:run}
    })
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({sources:records}))
  },[old,next])
  await page.goto(base+'#project/notes?section=artifacts&compare=align-0%2Calign-1')
  const left=page.locator('.dm-cell[data-run-id="align-0"]')
  await expect(left).toHaveCount(8)
  expect(await left.evaluateAll(nodes=>nodes.map(n=>n.getAttribute('data-field'))))
    .toEqual(['引言','时间表','回复','回复 · 2','来信','回复 · 3','落款','附录'])
  await expect(page.locator('.dm-cell[data-change]')).toHaveCount(2)
  await page.keyboard.press('F7')
  await expect(page.locator('[data-located]').last()).toHaveAttribute('data-field','时间表')
  await page.keyboard.press('F7')
  await expect(page.locator('[data-located]').last()).toHaveAttribute('data-field','回复')
  await page.getByRole('button',{name:'只看变化'}).click()
  await expect(left).toHaveCount(2)
})
