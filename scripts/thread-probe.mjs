// node scripts/thread-probe.mjs [http://127.0.0.1:5173/]
import { chromium } from 'playwright'

const base = process.argv[2] || process.env.WORKBENCH_TEST_URL || new URL('../dist/workbench.html', import.meta.url).href
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ viewport: { width: 1270, height: 710 } })
  await page.addInitScript(() => {
    const voice = Array.from({ length: 160 }, (_, i) => {
      const id = 'task-' + i
      const key = 'message-' + i
      const title = '协作资料整理 ' + i
      return {
        id: key, body: title, runId: id,
        execution: {
          id, title, project: '回声通讯', projectId: 'echo', sessionId: 'voice',
          workflow: '文献整理', workflowId: 'literature',
          source: { sessionId: 'voice', messageId: key, attachmentIds: [] },
          status: 'running', elapsed: 0, submittedAt: Date.now() - (160 - i) * 46000,
          workers: [{ id: id + '-root', name: '主控', task: title, action: '整理', instruction: title, state: 'running', glyph: 'control' }],
          sample: { request: title, artifactTitle: '交付 ' + i, reply: '交付完成' + i, paragraphs: [{ title: '交付内容', text: title }] },
        },
      }
    })
    localStorage.setItem('workbench.v1.feedback', JSON.stringify({ voice }))
  })
  await page.goto(base + '#session/voice')
  await page.waitForTimeout(200)
  await page.locator('.turn').first().waitFor()
  const turns = await page.locator('.turn').count()
  const nodes = await page.locator('.thread *').count()
  // Synthetic input to forced layout. Does not include OS typing or browser paint.
  const inputMs = await page.evaluate(async () => {
    const el = document.querySelector('.compose-box textarea')
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set
    const times = []
    for (let i = 0; i < 6; i++) {
      await new Promise(resolve => requestAnimationFrame(resolve))
      const start = performance.now()
      setter.call(el, '写作计划'.repeat(i + 1))
      el.dispatchEvent(new InputEvent('input', { bubbles: true }))
      await Promise.resolve()
      void el.offsetHeight
      times.push(+(performance.now() - start).toFixed(1))
    }
    return times
  })
  const sorted = [...inputMs].sort((a, b) => a - b)
  const medianMs = +((sorted[2] + sorted[3]) / 2).toFixed(1)
  console.log(JSON.stringify({ base, turns, nodes, inputMs, medianMs }))
} finally {
  await browser.close()
}
