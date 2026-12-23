import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const session = pathToFileURL('dist/workbench.html').href + '#session/voice'
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

// ASCII only so string positions and byte offsets are identical. Different page
// orientations let us check navigation without depending on the page label.
function twoPagePdf() {
  const content = (label: string) => {
    const stream = 'BT /F1 18 Tf 30 180 Td (' + label + ') Tj ET\n'
    return '<< /Length ' + stream.length + ' >>\nstream\n' + stream + 'endstream'
  }
  const page = (box: string, contents: number) =>
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ' + box + '] /Resources << /Font << /F1 7 0 R >> >> /Contents ' + contents + ' 0 R >>'
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>',
    page('320 480', 5), page('480 320', 6),
    content('First page'), content('Second page'),
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ]
  let pdf = '%PDF-1.4\n'
  const offsets = ['0000000000 65535 f ']
  objects.forEach((object, i) => {
    offsets.push(String(pdf.length).padStart(10, '0') + ' 00000 n ')
    pdf += (i + 1) + ' 0 obj\n' + object + '\nendobj\n'
  })
  const xref = pdf.length
  pdf += 'xref\n0 ' + offsets.length + '\n' + offsets.join('\n') + '\n'
  pdf += 'trailer\n<< /Size ' + offsets.length + ' /Root 1 0 R >>\nstartxref\n' + xref + '\n%%EOF\n'
  return Buffer.from(pdf, 'ascii')
}

async function upload(page: Page, buffer: Buffer) {
  const external: string[] = []
  await page.context().route(/^https?:/, route => {
    external.push(route.request().url())
    return route.abort()
  })
  await page.goto(session)
  await page.locator('.compose-box input[type=file]').setInputFiles({
    name: '交付.pdf', mimeType: 'application/pdf', buffer,
  })
  await button(page, '预览 交付.pdf').click()
  return external
}

test('离线 PDF 用画布展示两页，支持翻页、缩放和右键下载', async ({ page }) => {
  const external = await upload(page, twoPagePdf())
  const viewer = page.locator('.file-viewer')
  const canvas = viewer.locator('.file-pdf canvas').first()
  await expect(canvas).toBeVisible()
  await expect(viewer.locator('object,embed,iframe')).toHaveCount(0)
  const portrait = () => canvas.evaluate(el => el instanceof HTMLCanvasElement && el.height > el.width && el.width > 100)
  await expect.poll(portrait).toBe(true)
  await button(page, '下一页').click()
  await expect.poll(() => canvas.evaluate(el => el instanceof HTMLCanvasElement && el.width > el.height && el.height > 100)).toBe(true)
  await button(page, '上一页').click()
  await expect.poll(portrait).toBe(true)
  const width = () => canvas.evaluate(el => el.getBoundingClientRect().width)
  const start = await width()
  await button(page, '放大 PDF').click()
  await expect.poll(width).toBeGreaterThan(start)
  const enlarged = await width()
  await button(page, '缩小 PDF').click()
  await expect.poll(width).toBeLessThan(enlarged)
  await canvas.click({ button: 'right' })
  await expect(page.getByRole('menuitem', { name: '下载文件', exact: true })).toBeVisible()
  expect(external).toEqual([])
})

test('PDF 头尾正确但对象损坏时显示文件回退提示', async ({ page }) => {
  const external = await upload(page, Buffer.from('%PDF-1.4\ninvalid object\n%%EOF\n'))
  await expect(page.locator('.file-fallback')).toBeVisible()
  await expect(page.locator('.file-viewer object, .file-viewer embed, .file-viewer iframe, .file-pdf canvas')).toHaveCount(0)
  expect(external).toEqual([])
})
