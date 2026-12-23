import { test,expect } from 'playwright/test'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'
import { addFiles, describe, encodeAttachments, parseAttachments, rowsFromServer } from '../src/forchat/chat/attachmentProtocol'

test('真实消息附件只采用服务器标识，文本内联，媒体固定从原会话读取',()=>{
  const id='a-'+('7'.repeat(32))
  const files=parseAttachments([
    {id,kind:'image',name:'截图.png',url:'https://example.invalid/not-our-project'},
    {id:'a-'+('8'.repeat(32)),kind:'text',name:'说明.txt',text:'不能丢失原文'},
  ])
  const [photo,doc]=rowsFromServer('s-abcdef123456',files)
  expect(photo.url).toBe('/sessions/s-abcdef123456/attachments/'+id)
  expect(doc.text).toBe('不能丢失原文')
  expect(doc.url).toBe('')
  expect(rowsFromServer('s-other',files)[0].id).not.toBe(photo.id)
  expect(()=>rowsFromServer('../private',files)).toThrow()
  expect(parseAttachments(undefined)).toEqual([])
  expect(()=>parseAttachments([...files,files[0]])).toThrow()
  for(const bad of ['', undefined, '..','../filename','a/b','a?#','\\']) {
    expect(()=>parseAttachments([{id:bad,kind:'text',name:'invalid.txt'}])).toThrow()
  }
})

test('真实会话待发原件不经 IndexedDB，保留同名原件、中文和次序，载荷不夹带本地 ID',async()=>{
  const one=new File(['第一份'],'说明.md')
  const two=new File([new Uint8Array([255,254,0x8C,0x4E])],'说明.md')
  const original=[one]
  const files=addFiles(original,[two])
  expect(original).toEqual([one])
  expect(describe(one).id).toBe(describe(one).id)
  expect(describe(one).id).not.toBe(describe(two).id)
  await expect(encodeAttachments(files)).resolves.toEqual([
    {kind:'text',name:'说明.md',text:'第一份'},
    {kind:'text',name:'说明.md',text:'二'},
  ])
  expect(()=>addFiles(files,[new File(['pdf'],'说明.pdf',{type:'application/pdf'})])).toThrow('无法发送')
  expect(()=>addFiles(files,Array(9).fill(one))).toThrow('10 个附件')
  await expect(encodeAttachments([new File([' '],'空.txt')])).rejects.toThrow('为空')
  await expect(encodeAttachments([new File(['bad'],'伪造.png')])).rejects.toThrow('图片内容')
  await expect(encodeAttachments([new File(['bad'],'伪造.webm',{type:'audio/webm'})])).rejects.toThrow('WebM')
  await expect(encodeAttachments([new File(['𠀀'.repeat(1_000_000)],'甲.txt'),new File(['乙'.repeat(1_000_001)],'乙.txt')]))
    .rejects.toThrow('200 万字符')
})

test('无存储权限时仍能将已选图片和文本转为 ForChat 请求',async({page})=>{
  // Serve the real pure functions from memory. No server or credentials are involved.
  const modules=new Map<string,string>()
  for(const file of ['files/files','files/protocol','forchat/api','forchat/mode','forchat/chat/attachmentProtocol']) {
    const source=await readFile('src/'+file+'.ts','utf8')
    modules.set('/'+file,ts.transpileModule(source,{
      compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext},
    }).outputText)
  }
  await page.route('**/*',route=>{
    const path=new URL(route.request().url()).pathname
    if(path==='/')return route.fulfill({contentType:'text/html',body:'<body></body>'})
    const body=modules.get(path)
    return body?route.fulfill({body,contentType:'text/javascript'}):route.abort()
  })
  await page.goto('http://localhost/')
  const result=await page.evaluate(async()=>{
    for(const name of ['indexedDB','localStorage','sessionStorage'])Object.defineProperty(window,name,{
      get(){throw new Error('Unexpected storage access: '+name)},
    })
    const modulePath='/forchat/chat/attachmentProtocol'
    const host:typeof import('../src/forchat/chat/attachmentProtocol')=await import(modulePath)
    const canvas=document.createElement('canvas')
    canvas.width=canvas.height=10
    const url=canvas.toDataURL('image/png')
    const data=url.slice(url.indexOf(',')+1)
    const image=new File([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],'参考.png',{type:'image/png'})
    const text=new File(['附件说明'],'说明.txt',{type:'text/plain'})
    const encoded=await host.encodeAttachments(host.addFiles([image],[text]))
    return {encoded,data}
  })
  expect(result.encoded).toEqual([
    {kind:'image',name:'参考.png',media_type:'image/png',data:result.data},
    {kind:'text',name:'说明.txt',text:'附件说明'},
  ])
})
