import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const session = pathToFileURL('dist/workbench.html').href + '#session/voice'
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const frame = (page: Page) => page.frameLocator('iframe[title="静态网页预览"]')

async function openAttachment(page: Page, name: string, mimeType: string, source: string) {
  await page.goto(session)
  const composer = page.locator('.compose-box')
  await composer.locator('input[type=file]').setInputFiles({ name, mimeType, buffer: Buffer.from(source) })
  await composer.getByRole('button', { name: '预览 ' + name, exact: true }).click()
  await expect(page.locator('.file-plain')).toHaveText(source)
}

test('HTML 默认显示原文，静态预览保留样式、拦截外部资源及跳转，点选后引用元素', async ({ page }) => {
  const requests: string[] = []
  await page.context().route(/^https?:/, route => {
    requests.push(route.request().url())
    return route.abort()
  })
  const source = `<!doctype html><html><head>
    <style>@import "https://outside.invalid/theme.css";
      button { box-sizing: border-box; width: 160px; height: 44px; font-size: 17px;
        background-image:url(https://outside.invalid/bg.webp) }</style>
    <link rel="stylesheet" href="https://outside.invalid/style.css">
    </head><body>
      <form action="https://outside.invalid/send"><button onclick="parent.document.body.remove()">确认修改</button></form>
      <a href="https://outside.invalid/detail">查看详情</a>
      <img src="https://outside.invalid/cover.png">
      <iframe src="https://outside.invalid/embedded"></iframe>
      <meta name="description" content="示例页面">
      <script>document.title = '不应执行'</script>
    </body></html>`
  await openAttachment(page, '页面样稿.html', 'text/html', source)
  await expect(page.locator('iframe[title="静态网页预览"]')).toHaveCount(0)
  await button(page, '网页预览').click()
  const preview = frame(page)
  const target = preview.getByRole('button', { name: '确认修改' })
  await expect(target).toHaveCSS('font-size', '17px')
  await expect(target).toHaveCSS('background-image','none')
  await expect(target).not.toHaveAttribute('onclick',/.+/)
  await expect(preview.locator('form')).not.toHaveAttribute('action',/.+/)
  await expect(preview.locator('img')).not.toHaveAttribute('src',/.+/)
  await expect(preview.locator('script,link,iframe,body meta')).toHaveCount(0)
  await preview.getByText('查看详情', { exact: true }).click()
  await expect(target).toBeVisible()
  await expect(page).toHaveURL(session)
  await button(page, '选取元素').click()
  await target.hover()
  const label = page.locator('.html-inspector-label')
  await expect(label).toBeVisible()
  await expect(label).toContainText(/button/i)
  await expect(label).toContainText(/160\s*[×x]\s*44/i)
  await target.click()
  await expect(page.locator('.compose-box .ref-line')).toContainText('确认修改')
  expect(requests).toEqual([])
})

test('静态网页里的右键菜单可直接引用元素', async ({ page }) => {
  await openAttachment(page, '会话.html', 'text/html', '<button>保存草稿</button>')
  await button(page, '网页预览').click()
  await frame(page).getByRole('button', { name: '保存草稿' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: '引用元素', exact: true }).click()
  await expect(page.locator('.compose-box .ref-line')).toContainText('保存草稿')
})

test('普通文本可引用选中的片段，不附加相邻段落', async ({ page }) => {
  const excerpt = '保留输入草稿'
  await openAttachment(page, '交互说明.txt', 'text/plain', '开头段落\n' + excerpt + '\n末尾段落')
  await page.locator('.file-plain').evaluate((el, phrase) => {
    const text = el.firstChild!
    const start = text.textContent!.indexOf(phrase)
    const range = document.createRange()
    range.setStart(text, start)
    range.setEnd(text, start + phrase.length)
    const selection = window.getSelection()!
    selection.removeAllRanges()
    selection.addRange(range)
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
  }, excerpt)
  await button(page, '引用所选文字').click()
  const reference = page.locator('.compose-box .ref-line')
  await expect(reference).toContainText(excerpt)
  await expect(reference).not.toContainText(/开头段落|末尾段落/)
})
