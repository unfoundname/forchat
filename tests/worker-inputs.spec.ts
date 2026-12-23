import { expect, test } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { runs, type Run } from '../src/data/runs'
import { textFile } from '../src/files/files'
import { runFiles } from '../src/files/runFiles'

function dynamicRun(): Run {
  const source = runs.find(run => run.id === 'voice')!
  return {
    ...source,
    id: 'test-voice',
    submittedAt: 1000,
    sample: {
      request: '检查通话状态',
      reply: '已生成通话记录',
      artifactTitle: '检查结果',
      paragraphs: [{ title: '状态', text: '静音切换正常' }],
    },
    workers: source.workers.slice(0, 3).map(w => ({ ...w, state: 'done', delivery: 2 })),
  }
}

test('Worker 附件与 Agent 简报遵守分配范围，空列表和未指定分别处理', () => {
  const run = dynamicRun()
  const worker = run.workers[1]
  const files = [
    textFile('设备清单.md', '麦克风', { id: 'id1', origin: 'user' }),
    textFile('窗口规范.md', '通话栏', { id: 'id2', origin: 'user' }),
    textFile('本地草案.md', '未发送', { id: 'id3', origin: 'user', localOnly: true }),
  ]
  for (const [inputIds, expected] of [
    [['id1'], ['id1']],
    [[], []],
    [undefined, ['id1', 'id2']],
    [['id3'], []],
  ] as [string[] | undefined, string[]][]) {
    worker.inputIds = inputIds
    const rows = runFiles(run, files, worker.id)
    expect(rows.filter(row => row.origin === 'user').map(row => row.id)).toEqual(expected)
    const brief = rows.find(row => row.resource === 'brief' && row.origin === 'agent')
    expect(brief?.text).toContain(worker.instruction)
    for (const file of files) {
      expect(brief?.text?.includes(file.name)).toBe(expected.includes(file.id))
    }
  }
})

test('动态预演保留任务文件名、执行记录和交付轮次，未交付的运行不展示最终产物', () => {
  const run = dynamicRun()
  const worker = run.workers[1]
  const report = runFiles(run, [], worker.id).find(file => file.resource === 'artifacts')
  expect(report).toMatchObject({ name: worker.task + '.md', delivery: 2, workerId: worker.id })
  expect(report?.text).toContain('执行记录')
  expect(report?.text).toContain('预演')
  for (const status of ['running', 'failed', 'stopped', 'queued', 'paused'] as const) {
    expect(runFiles({ ...run, status }).filter(f => f.resource === 'delivery-files'), status).toHaveLength(0)
  }
})

test('返修事件仅写入对应 Worker 的执行报告', () => {
  const run = dynamicRun()
  const [, owner, sibling] = run.workers
  const text = '返修首次通话时计时器重置的问题'
  run.events = [{ at: 2000, kind: 'retry', workerId: owner.id, delivery: 1, text }]
  const reports = runFiles(run).filter(file => file.resource === 'artifacts')
  expect(reports.find(f => f.workerId === owner.id)?.text).toContain(text)
  const other = reports.find(f => f.workerId === sibling.id)
  expect(other?.text).toContain('执行记录')
  expect(other?.text).not.toContain(text)
})

test('动态运行允许停止并替换单个子实例，保留原指令和输入分配',async({page})=>{
  const button=(name:string)=>page.getByRole('button',{name,exact:true})
  await page.goto(pathToFileURL('dist/workbench.html').href+'#project/echo')
  await button('新建项目会话').click()
  await page.locator('.compose-box input[type=file]').setInputFiles({
    name:'说明.txt',mimeType:'text/plain',buffer:Buffer.from('只给主控的附件'),
  })
  await expect(page.locator('.compose-box .attachment-open')).toHaveCount(1)
  await page.getByRole('textbox',{name:'会话输入框'}).fill('接入双向语音通话')
  await button('发送需求').click()
  await page.locator('.turn').getByRole('button',{name:'查看拓扑'}).click()
  await page.locator('.vertex').filter({hasText:'项目主控'}).click()
  await expect(button('停止 Worker')).toHaveCount(0)
  await page.locator('.details .child-task').first().click()
  await expect(button('停止 Worker')).toBeVisible()
  const instruction=await page.locator('#instruction').innerText()
  await button('停止 Worker').click()
  await expect(page.locator('.details .stage')).toContainText('已停止')
  await expect(button('停止 Worker')).toHaveCount(0)
  await button('替换 Worker').click()
  await expect(page.locator('.worker-controls')).toContainText('第 2 轮交付')
  await expect(page.locator('.worker-activity')).toContainText('替换实例')
  await expect(page.locator('#instruction')).toHaveText(instruction)
  await button('文件').click()
  await expect(page.locator('.worker-files')).toContainText('本实例未收到用户附件')
  await expect(page.locator('.worker-files')).not.toContainText('说明.txt')
})

