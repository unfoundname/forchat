import { expect, test, type Page } from 'playwright/test'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'
import { fileItem, textFile, type FileItem } from '../src/files/files'
import { mapAttachment, supportsHandoff, validateForChat } from '../src/files/protocol'

const text = (body:string,name='说明.txt') => textFile(name,body,{origin:'user'})
function media(mime:string,size:number):FileItem {
  return {...fileItem(new File([],'sample',{type:mime})),size}
}

test('仅主动附加的原生输入可交接，其他格式无需读取正文',async()=>{
  const accepted = [text('请保持通话栏横向排列')]
  const previewOnly = [
    media('application/pdf',4096), media('video/webm',8000), media('audio/mpeg',5200),
    media('application/octet-stream',1024), media('image/avif',300), media('image/svg+xml',400),
    textFile('简报.md','Agent 的附件'), textFile('小结.md','Worker 的附件',{origin:'worker'}),
  ]
  expect(previewOnly.some(supportsHandoff)).toBe(false)
  expect(await validateForChat([...accepted,...previewOnly])).toEqual({accepted,previewOnly})
  await expect(mapAttachment(previewOnly[0])).rejects.toThrow('本地预览')
  expect(await mapAttachment(accepted[0])).toEqual({kind:'text',name:'说明.txt',text:'请保持通话栏横向排列'})
})

test('数量、文件名、空白与码点总数遵循原生上限',async()=>{
  const ten = Array.from({length:10},()=>text('甲'))
  expect((await validateForChat(ten)).accepted).toHaveLength(10)
  await expect(validateForChat([...ten,text('乙')])).rejects.toThrow('10 个附件')
  await expect(validateForChat([text('  \r\n')])).rejects.toThrow('文本附件为空')
  await expect(validateForChat([text('正文','名'.repeat(257))])).rejects.toThrow('256')
  const pair = [text('𠀀'.repeat(1000000)),text('甲'.repeat(1000000))]
  expect((await validateForChat(pair)).accepted).toHaveLength(2)
  await expect(validateForChat([...pair,text('乙')])).rejects.toThrow('200 万字符')
  await expect(mapAttachment(text('a'.repeat(2000001)))).rejects.toThrow('200 万字符')
})

test('图像和录音按解码前的文件字节数检查单项及合计',async()=>{
  const ten = 10*1024*1024
  await expect(validateForChat([media('image/png',ten+1)])).rejects.toThrow('10 MiB')
  await expect(validateForChat([media('audio/webm',ten+1)])).rejects.toThrow('10 MiB')
  await expect(validateForChat([media('image/jpeg',ten),media('audio/webm',ten),media('image/gif',1)]))
    .rejects.toThrow('20 MiB')
})

// Exercise the actual browser storage and decoders with in-memory modules.
// The test origin never reaches a server and does not access the user's workbench.
type BrowserFiles = typeof import('../src/files/files') & typeof import('../src/files/protocol')
declare global { interface Window { attachmentTest:BrowserFiles } }
async function openHarness(page:Page) {
  const modules = new Map<string,string>()
  for (const name of ['files','protocol','forchat/mode']) {
    const source = await readFile((name==='forchat/mode'?'src/':'src/files/')+name+'.ts','utf8')
    modules.set('http://localhost/'+name,ts.transpileModule(source,{
      compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext},
    }).outputText)
  }
  await page.route('**/*',route=>{
    const url = route.request().url()
    if (url==='http://localhost/') return route.fulfill({contentType:'text/html',body:
      '<script type="module">import * as db from "/files"; import * as api from "/protocol"; window.attachmentTest={...db,...api}</script>'})
    const body = modules.get(url)
    return body ? route.fulfill({contentType:'text/javascript',body}) : route.abort()
  })
  await page.goto('http://localhost/')
  await page.waitForFunction(()=>!!window.attachmentTest)
}

test('IndexedDB 引用经刷新后仍能生成原生载荷，不将正文或 base64 存入 localStorage',async({page})=>{
  await openHarness(page)
  const items = await page.evaluate(async()=>{
    const canvas = document.createElement('canvas')
    canvas.width = 16
    canvas.height = 16
    const ctx = canvas.getContext('2d')!
    ctx.fillRect(0,0,16,16)
    const files = [new File(['明确的本地测试内容'],'测试.md',{type:'text/markdown'})]
    for (const format of ['png','jpeg','webp']) {
      const type = 'image/'+format
      const blob = await new Promise<Blob>(resolve=>canvas.toBlob(data=>resolve(data!),type))
      files.push(new File([blob],'测试.'+format,{type}))
    }
    const gif = Uint8Array.from(atob('R0lGODlhAQABAIABAAAAAP///yH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='),c=>c.charCodeAt(0))
    files.push(new File([gif],'测试.gif',{type:'image/gif'}))
    return window.attachmentTest.importFiles(files)
  })
  expect(items.every(f=>f.text===undefined)).toBe(true)
  await page.reload()
  const result = await page.evaluate(async files=>{
    const db = window.attachmentTest
    const {accepted} = await db.validateForChat(files)
    const input = await Promise.all(accepted.map(db.mapAttachment))
    const raw = await Promise.all(files.slice(1).map(async f=>[...new Uint8Array(await (await db.fileBlob(f)).arrayBuffer())]))
    return {input,raw,storage:Object.keys(localStorage)}
  },items)
  expect(result.storage).toEqual([])
  expect(result.input[0]).toEqual({name:'测试.md',kind:'text',text:'明确的本地测试内容'})
  result.input.slice(1).forEach((payload,i)=>{
    expect(payload.kind).toBe('image')
    expect(payload).toMatchObject({media_type:items[i+1].mime})
    if (payload.kind==='image') expect(Buffer.from(payload.data,'base64')).toEqual(Buffer.from(result.raw[i]))
  })
})

test('校验 WebM/Opus 音轨和实际数据块，拒绝伪造媒体、损坏文本及缺失文件',async({page})=>{
  await openHarness(page)
  const result = await page.evaluate(async()=>{
    const db = window.attachmentTest
    const pack = (tag:number[],body:number[]) => [...tag,128+body.length,...body]
    const ascii = (text:string) => [...new TextEncoder().encode(text)]
    const header = pack([0x1a,0x45,0xdf,0xa3],pack([0x42,0x82],ascii('webm')))
    const track = pack([0xae],[
      ...pack([0xd7],[1]),...pack([0x83],[2]),...pack([0x86],ascii('A_OPUS')),
      ...pack([0x63,0xa2],[...ascii('OpusHead'),1,1,0,0,128,187,0,0,0,0,0]),
      ...pack([0xe1],pack([0x9f],[1])),
    ])
    const prefix = [...header,0x18,0x53,0x80,0x67,0xff,...pack([0x16,0x54,0xae,0x6b],track)]
    const packet = pack([0xa3],[0x81,0,0,128,248,255,254])
    const data = [...prefix,0x1f,0x43,0xb6,0x75,0xff,...packet]
    const audio = (raw:number[]) => new File([new Uint8Array(raw)],'录音.webm',{type:'audio/webm;codecs=opus'})
    const png = new Uint8Array(32)
    png.set([137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,0,0,39,16,0,0,39,16])
    const [good,...bad] = await db.importFiles([
      audio(data),audio(prefix),audio(data.slice(0,-1)),
      new File([png],'过大.png',{type:'image/png'}),
      new File(['并非图片'],'伪造.jpg',{type:'image/jpeg'}),
      new File([new Uint8Array([254])],'损坏.txt',{type:'text/plain'}),
    ])
    const value = await db.mapAttachment(good)
    await db.discardFile(good)
    const messages = []
    for (const file of [...bad,good]) {
      try { await db.validateForChat([file]); messages.push('unexpected') }
      catch(error) { messages.push((error as Error).message) }
    }
    return {messages,value,expected:btoa(String.fromCharCode(...data))}
  })
  expect(result.value).toEqual({kind:'audio',media_type:'audio/webm',name:'录音.webm',data:result.expected})
  expect(result.messages).toEqual([
    expect.stringMatching(/WebM/),expect.stringMatching(/WebM/),expect.stringContaining('4000 万'),
    expect.stringContaining('图片内容'),expect.stringContaining('UTF-8'),expect.stringContaining('未找到附件'),
  ])
})

