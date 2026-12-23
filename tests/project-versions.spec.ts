import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { projectVersions, runStage, machineStage, hasResult, isProcessing } from '../src/project/versionModel'
import { runs, type Run } from '../src/data/runs'
import { repositories } from '../src/data/repositories'

const root=pathToFileURL('dist/workbench.html').href

test('同名目录隔离，重试与返修保留原版本，机器检查与人工验收分别判断',()=>{
  const project={...repositories[0],id:'local-a',project:'同名文件夹'}
  const first: Run={...runs[0],id:'first',project:project.project,projectId:project.id,sessionId:'s',status:'feedback'}
  const revision: Run={...first,id:'revision',status:'failed',revisionOf:first.id,
    checks:[{label:'检查',detail:'失败',status:'fail'}]}
  const retry:Run={...first,id:'retry',status:'review',retryOf:revision.id,baseRunId:first.id,
    checks:[{label:'检查',detail:'成功',status:'pass'}]}
  const active:Run={...first,id:'active',status:'running',phase:'checking'}
  const wrong={...first,projectId:'local-b',id:'other'}
  const records=[active,retry,revision,first,wrong]
  const session={id:'s',title:'本地会话',project:project.project,projectId:project.id,
    runIds:[first.id,revision.id,retry.id,active.id,wrong.id]}
  const history=projectVersions(records,[session],project)
  expect(history.rows.map(row=>row.version)).toEqual([1,3,2,1])
  expect(history.children.get(first.id)?.[0]).toBe(revision)
  expect(runStage(first,[])).toBe('已反馈')
  expect(machineStage(revision)).toBe('机器检查未通过')
  expect(hasResult(revision)).toBe(false)
  expect(isProcessing(active)).toBe(true)
  expect(runStage(active,[])).toBe('机器验收中')
  expect(machineStage(retry)).toBe('机器检查通过')
  expect(runStage(retry,[])).toBe('待验收')
  expect(runStage(retry,[retry.id])).toBe('已通过')
})

test('项目交付物筛选、定位运行及窄屏呈现',async ({page})=>{
  await page.goto(root+'#project/echo?section=artifacts')
  const list=page.locator('.versions')
  await expect(list.getByText('候选交付',{exact:false}).first()).toBeVisible()
  await page.getByRole('button',{name:'筛选运行状态'}).click()
  await page.getByRole('menuitemradio',{name:'待验收'}).click()
  await expect(list.locator('.project-version')).toHaveCount(1)
  await expect(list.locator('.version-status')).toContainText('待验收')
  for(const [width,height] of [[1440,900],[970,720],[390,820],[320,640]]) {
    await page.setViewportSize({width,height})
    expect(await page.evaluate(()=>[...document.querySelectorAll('.project-tabs,.versions,.version-actions,.version-tools,.outputs')]
      .filter(el=>el.clientWidth+2<el.scrollWidth).map(el=>el.className))).toEqual([])
  }
  await list.locator('.outputs button').first().click()
  await expect(page.locator('.session-head')).toContainText('未读消息计数修复')
})

test('跨会话从同一基线派生两个版本，编号不随会话列表反转，重试不再作为返修',()=>{
  const repo=repositories[0]
  function run(id:string,sessionId:string,submittedAt:number,other:Partial<Run>={}):Run {
    return {...runs[0],project:repo.project,projectId:repo.id,id,sessionId,submittedAt,...other}
  }
  const base=run('approved','s1',100,{status:'done'})
  const left=run('left','s2',200,{baseRunId:base.id})
  const right=run('right','s3',300,{baseRunId:base.id})
  const revision=run('revision','s3',400,{revisionOf:right.id,baseRunId:base.id})
  const retry=run('retry','s3',500,{retryOf:revision.id,revisionOf:right.id,baseRunId:base.id})
  const records=[retry,revision,right,left,base]
  const sessions=['s3','s2','s1'].map(id=>({
    id,title:id,project:repo.project,projectId:repo.id,
    runIds:records.filter(r=>r.sessionId===id).reverse().map(r=>r.id),
  }))
  for(const order of [sessions,[...sessions].reverse()]) {
    const h=projectVersions(records,order,repo)
    expect(h.rows.map(item=>item.version)).toEqual([5,4,3,2,1])
    expect(h.rows.every(item=>item.root===base.id)).toBe(true)
    expect(h.parents.get(retry.id)).toEqual([{id:revision.id,kind:'retry'},{id:base.id,kind:'base'}])
    expect(h.children.get(right.id)?.map(item=>item.id)).toEqual([revision.id])
    expect(h.children.get(base.id)?.map(item=>item.id)).toEqual([left.id,right.id,revision.id,retry.id])
  }
})

