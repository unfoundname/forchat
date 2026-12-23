import { expect, test } from 'playwright/test'
import { dispatch, durationSeconds, progress } from '../src/session/execution'
import { initialFlows, initialWorkers } from '../src/studio/seeds'
import { runs } from '../src/data/runs'

const input = {
  id: 'demo', requestId: 'user-request', sessionId: 'discussion', project: '回声通讯',
  body: '给聊天窗口增加语音通话，拔掉耳机以后要保持静音。',
  filenames: ['通话栏草图.png'], flows: initialFlows, workers: initialWorkers, now: 0,
}

test('按提交时间还原运行状态，机器检查结束后停在人工验收', () => {
  const start = dispatch(input)
  expect(progress(start, 0)).toBe(start)
  expect(start.workers[0].state).toBe('running')
  expect(start.workers.slice(1).every(w => w.state === 'waiting')).toBe(true)
  const middle = progress(start, 20_000)
  expect(middle.elapsed).toBe(20)
  expect(middle.status).toBe('running')
  expect(middle.workers.some(w => w.state === 'done')).toBe(true)
  expect(middle.workers.some(w => w.parent && w.state === 'running')).toBe(true)
  const end = progress(middle, 45_000)
  expect(end.status).toBe('review')
  expect(end.workers.every(w => w.state === 'done')).toBe(true)
  expect(end.elapsed).toBeGreaterThanOrEqual(25)
  expect(end.deliveredAt).toBe(end.elapsed * 1000)
  expect(end).toEqual(progress(start, 3_600_000))
  expect(progress(end, 90_000)).toBe(end)
  expect(start.elapsed).toBe(0)
  expect(progress(runs[0], Date.now())).toBe(runs[0])
})

test('同一会话按需求切换工作流，反馈继承上次来源，局部修改只派发少数实例', () => {
  const parentRun = dispatch(input)
  const followUp = dispatch({ ...input, id: 'rev', requestId: 'second', body: '把挂断按钮再放大一点', parentRun })
  expect(parentRun.workflowId).toBe('fullstack')
  expect(followUp).toMatchObject({ sessionId: input.sessionId, revisionOf: 'demo', workflowId: 'optimize' })
  expect(followUp.workers[0].instruction).toContain(parentRun.title)
  expect(followUp.workers.length).toBeLessThanOrEqual(4)
  for (const [body, expected] of [
    ['整理一下这些文献里的引用', 'literature'],
    ['帮我写一份守塔人的小传', 'character'],
    ['在第三章埋下伏笔', 'novel'],
    ['大文件断点续传', 'files'],
    ['按发言人搜索历史消息', 'search'],
    ['群消息增加免打扰', 'messages'],
    ['修复未读数回跳的问题', 'fix'],
  ]) expect(dispatch({ ...input, body }).workflowId).toBe(expected)
})

test('共享定义按上级独立派发，需求、附件和交付说明可以追溯', () => {
  const result = dispatch(input)
  expect(result).toEqual(dispatch(input))
  expect(result.branch).toBeUndefined()
  expect(result.workers[0].requirementId).toBe(input.requestId)
  expect(result.workers[0].instruction).toContain(input.body)
  expect(result.workers[0].instruction).toContain(input.filenames[0])
  const graph = input.flows.find(f => f.id === result.workflowId)!
  const byId = new Map(result.workers.map(w => [w.id, w]))
  expect(byId.size).toBe(result.workers.length)
  for (const w of result.workers) {
    expect(w.id).toContain(input.id)
    expect(w.checks?.length).toBeGreaterThan(0)
    if (!w.parent) continue
    expect(w.requirementId).toBe('req-' + w.id)
    expect(graph.edges).toContainEqual([byId.get(w.parent)?.definitionId, w.definitionId])
  }
  const reviews = result.workers.filter(w => w.definitionId === 'review')
  expect(new Set(reviews.map(w => w.parent)).size).toBe(3)
  expect(new Set(reviews.map(w => w.instruction)).size).toBe(3)
  for (const review of reviews) {
    expect(result.workers.filter(w => w.parent === review.id && w.definitionId === 'qa')).toHaveLength(1)
  }
  expect(result.sample?.request).toBe(input.body)
  expect(result.sample?.reply).toContain(graph.name)
  expect(result.sample?.paragraphs.length).toBeGreaterThanOrEqual(3)
  const document = result.sample!.paragraphs.map(p => p.text).join('\n')
  expect(document).toContain(input.body)
  expect(document).toContain(input.filenames[0])
  expect(document).toContain('通话')
})

test('同一模板在不同分支按层级派发，独立验收等整合后才开始', () => {
  const body = `按需求拆分：
1. 联系人
   - 搜索
   - 备注
   - 备注
2. 群聊
   - 搜索
   - 角色管理
     - 群主转让`
  const run = dispatch({ ...input, body, now: 3000 })
  expect(run.workflowId).toBe('requirement-driven')
  const [root] = run.workers
  const work = run.workers.filter(w => w.definitionId === 'work')
  const children = (parent: string) => work.filter(w => w.parent === parent)
  const [contacts, group] = children(root.id)
  expect(children(root.id).map(w => w.task)).toEqual(['联系人', '群聊'])
  expect(children(contacts.id).map(w => w.task)).toEqual(['搜索', '备注'])
  expect(children(group.id).map(w => w.task)).toEqual(['搜索', '角色管理'])
  expect(children(children(group.id)[1].id)[0].task).toBe('群主转让')
  expect(new Set(work.map(w => w.requirementId)).size).toBe(7)
  expect(run.workers.filter(w => w.auxiliary)).toHaveLength(1)
  expect(run.workers.at(-1)).toMatchObject({ definitionId:'reviewer', parent:root.id, state:'waiting' })
  const finish = run.submittedAt! + durationSeconds(run) * 1000
  const check = progress(run, finish - 4000)
  expect(check.workers.filter(w => w.definitionId === 'work').every(w => w.state === 'done')).toBe(true)
  expect(check.workers.at(-1)?.state).toBe('running')
  expect(progress(run, finish).status).toBe('review')
})

test('工作量和深度受限时，上级接手剩余目标并保留独立验收', () => {
  const flow = initialFlows.find(f => f.id === 'requirement-driven')!
  const go = (body: string, maxDepth = 4, maxWorkers = 24) => dispatch({
    ...input, body, filenames: [], flows: [{ ...flow, maxDepth, maxWorkers }],
  })
  const small = go('需求驱动开发：调整标题')
  expect(small.workers.map(w => w.definitionId)).toEqual(['lead', 'work', 'reviewer'])
  const nested = go('1. 登录\n1.1 手机登录\n1.1.1 发送验证码\n1.1.1.1 重试\n1.1.1.1.1 冷却计时')
  expect(nested.workers.map(w => w.task).slice(1,-1)).toEqual(['登录','手机登录','发送验证码','重试'])
  expect(nested.workers.at(-2)?.instruction).toContain('冷却计时')
  const limited = go('按需求拆分：账户：登录、退出； 消息：转发、撤回', 2, 4)
  expect(limited.workers.map(w => w.task).slice(1)).toEqual(['账户', '消息', '独立验收'])
  expect(limited.workers[1].instruction).toContain('退出')
  expect(limited.workers[2].instruction).toContain('撤回')
})

test('多项目标自动选择需求驱动流程，数量上限保留整合与独立复核', () => {
  const run = dispatch({ ...input, body:'新增搜索、收藏、历史记录' })
  expect(run.workflowId).toBe('requirement-driven')
  expect(run.workers.filter(w => w.definitionId === 'work')).toHaveLength(3)
  const request = Array.from({length:35}, (_, i) => (i+1) + '. 导出表格' + (i+1)).join('\n')
  const large = dispatch({ ...input, body: request })
  expect(large.workers).toHaveLength(24)
  expect(large.workers[0].instruction).toContain('由本层一并交付：导出表格23')
  expect(large.workers.at(-1)?.auxiliary).toBe(true)
})

test('校验真实派发权限，跳过无效工作流并支持深层自定义关系', () => {
  const invalid = { ...input.flows[0], edges: [...input.flows[0].edges, ['qa', 'lead'] as [string,string]] }
  const workers = Array.from({ length: 12 }, (_, i) => ({
    ...input.workers[0], id: 'custom' + i, name: '职责' + i, delegates: i < 11 ? ['custom' + (i+1)] : [],
  }))
  const custom = {
    ...input.flows[0], id: 'custom', name: '分层审阅', root: workers[0].id,
    members: workers.map(w => w.id),
    edges: workers.slice(1).map((w, i): [string,string] => [workers[i].id, w.id]),
  }
  const run = dispatch({ ...input, flows: [invalid, custom], workers: [...input.workers, ...workers] })
  expect(run.workflowId).toBe(custom.id)
  expect(run.workers).toHaveLength(12)
  expect(() => dispatch({ ...input, flows: [invalid] })).toThrow('没有可运行的工作流')
  expect(() => dispatch({ ...input, flows: [custom], workers: workers.map(w => ({...w, delegates: []})) })).toThrow()
})
