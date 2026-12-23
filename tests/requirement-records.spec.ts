import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs, type Run } from '../src/data/runs'
import type { Repository } from '../src/data/repositories'
import { buildForest, filterForest, runStage, turnId } from '../src/requirements/model'
import type { Conversation, Turn } from '../src/session/model'

const repo:Repository = { id:'echo', project:'回声通讯', path:'demo', summary:'', branches:[] }
const owner:Conversation = { id:'voice', project:repo.project, title:'语音通话功能接入', runIds:[] }
const snapshot = runs.find(run=>run.id==='voice')!
const proposal:Turn = {
  id:'brief', body:'梳理后的说明',
  proposal:{status:'proposed',original:'在通话界面加上断线提示',title:'通话断线提示',acceptance:['弱网重连时显示提示','恢复后移除提示'],runIds:[]},
}

function execution(id:string):Run {
  return {
    ...snapshot,id,sessionId:owner.id,projectId:repo.id,
    workers:[
      {...snapshot.workers[0],id:'lead'},
      {...snapshot.workers[1],id:'helper',parent:'lead',auxiliary:true},
      {...snapshot.workers[2],id:'developer',parent:'helper'},
    ],
  }
}

test('重复 Worker ID 在各轮分别关联自己的上级与 Git 文件，跳过辅助节点并保留旧链接', () => {
  const first=execution('first'), second=execution('second')
  const session={...owner,runIds:[first.id,second.id,snapshot.id]}
  const patch=(runId:string)=>({runId,workerId:'developer',path:runId+'.ts',before:'',after:runId})
  const forest=buildForest([session],[first,second,snapshot],{},{
    ...repo, branches:[{name:'main',changes:[patch('first')],commits:[
      {hash:'a1',title:'提交',time:'12:00',files:[patch('second')]},
    ]}],
  })
  expect(forest.roots).toHaveLength(3)
  expect(forest.byWorkerId.has('developer')).toBe(false)
  for (const id of ['first','second']) {
    const parent=forest.forWorker(id,'lead')!
    const child=forest.forWorker(id,'developer')!
    expect(parent.children).toHaveLength(1)
    expect(child.parentId).toBe(parent.id)
    expect(child.ancestors[0]).toBe(parent)
    expect(forest.forWorker(id,'helper')).toBeUndefined()
    expect(parent.files.map(f=>f.patch.runId)).toEqual([id])
  }
  expect(forest.forWorker('first','developer')!.id).not.toBe(forest.forWorker('second','developer')!.id)
  expect(forest.forWorker('voice','voice-w2')).toBe(forest.byId.get('voice-w2'))
  expect(forest.byWorkerId.get('voice-w2')?.title).toBe('实现通话面板')
})

test('确认后的重试沿用提议根，只展开本轮分工；验收反馈另建主需求', () => {
  const initial=buildForest([owner],[],{voice:[proposal]},repo)
  const id=turnId(proposal.id)
  expect(initial.byId.get(id)?.stage).toBe('proposed')
  expect(filterForest(initial,'弱网重连','proposed','')?.matched.has(id)).toBe(true)
  const failed:Run={...execution('first'),status:'failed'}
  const retry:Run={...execution('second'),retryOf:failed.id,phase:'checking'}
  const request:Turn={...proposal,runId:retry.id,execution:retry,attempts:[failed],
    proposal:{...proposal.proposal!,status:'confirmed',runIds:[failed.id,retry.id]}}
  const forest=buildForest([owner],[retry,failed],{voice:[request]},repo)
  expect(forest.roots).toHaveLength(1)
  const current=forest.byId.get(id)!
  expect(current.stage).toBe('checking')
  expect(current.children.map(c=>c.run?.id)).toEqual([retry.id])
  expect(current.attempts?.[0].id).toBe(failed.id)
  expect(current.turn?.proposal?.original).toBe(proposal.proposal?.original)
  expect(forest.forWorker(failed.id,'developer')).toBe(current)
  const feedback:Turn={...proposal,id:'feedback',revise:retry.id}
  expect(buildForest([owner],[retry,failed],{voice:[request,feedback]},repo).roots).toHaveLength(2)
  for (const status of ['queued','paused','failed','stopped','feedback'] as const) {
    expect(runStage({...retry,status})).toBe(status)
  }
})

test('项目需求筛选待确认提议，核对原话、验收条件并回到对应会话', async ({page}) => {
  const url=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
  await page.addInitScript(turn => localStorage.setItem('workbench.v1.feedback',JSON.stringify({voice:[turn]})),proposal)
  await page.goto(url+'#project/echo?section=requirements')
  await page.getByRole('button',{name:'按状态筛选需求'}).click()
  await page.getByRole('menuitemradio',{name:'待确认'}).click()
  await expect(page.locator('.need-row')).toHaveCount(1)
  await page.locator('.need-name').filter({hasText:'通话断线提示'}).click()
  const details=page.locator('.need-card')
  await expect(details).toContainText('在通话界面加上断线提示')
  await expect(details.locator('.need-acceptance li')).toHaveText(proposal.proposal!.acceptance)
  await expect(details).not.toContainText('下发给')
  await details.getByRole('button',{name:'回到会话确认'}).click()
  await expect(page).toHaveURL(/#session\/voice$/)
})
