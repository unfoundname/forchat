import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const locate=(page:Page)=>page.locator('.user-says').getByRole('button',{name:'定位引用来源'}).last()
const phrase='核对这里的间距'
const original='未选中的部分 A\n'+phrase+'\n'+'无需引用的正文\n'.repeat(80)+phrase+'\n末尾'
const replacement=original.replace('部分 A','部分 B')
type TestWindow=Window&{
  fixture:{files:Record<string,string>;target:number;reads:string[];delay:number}
}

async function mutableFolder(page:Page) {
  await page.addInitScript(({original,replacement})=>{
    const fixture:TestWindow['fixture']={files:{'src/note.txt':original},target:0,reads:[],delay:0}
    function folder(name:string,index:number,prefix='') {
      return {kind:'directory',name,
        async queryPermission(){return 'granted'},
        async isSameEntry(other:object){return this===other},
        async *values():AsyncGenerator<object> {
          const files:Record<string,string>=index?{'src/note.txt':replacement}:
            {...fixture.files,'.env':original,'node_modules/archive.txt':original}
          const seen=new Set<string>()
          for(const path of Object.keys(files)) {
            if(!path.startsWith(prefix))continue
            const [name,...rest]=path.slice(prefix.length).split('/')
            if(seen.has(name))continue
            seen.add(name)
            if(rest.length)yield folder(name,index,prefix+name+'/')
            else yield {kind:'file',name,async getFile(){
              fixture.reads.push(index+'/'+path)
              if(fixture.delay)await new Promise(resolve=>setTimeout(resolve,fixture.delay))
              return new File([files[path]],name,{type:'text/plain',lastModified:11})
            }}
          }
        }}
    }
    const roots=[folder('稿件',0),folder('稿件',1)]
    Object.assign(window,{fixture,showDirectoryPicker:async({mode}:{mode:string})=>{
      if(mode!=='read')throw Error('Only read access is permitted')
      return roots[fixture.target]
    }})
  },{original,replacement})
  await page.goto(base)
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.new-thread')).toContainText('稿件')
  await button(page,'稿件').click()
  await button(page,'src').click()
  await button(page,'note.txt').click()
  await expect(page.locator('.file-plain')).toContainText('未选中的部分 A')
}

async function quote(page:Page) {
  await page.locator('.file-plain').evaluate((el,phrase)=>{
    const text=el.firstChild!
    const start=text.textContent!.lastIndexOf(phrase)
    const range=document.createRange()
    range.setStart(text,start);range.setEnd(text,start+phrase.length)
    const selection=window.getSelection()!
    selection.removeAllRanges()
    selection.addRange(range)
  },phrase)
  await button(page,'引用所选文字').click()
  await expect(page.locator('.agent-dock .ref-line')).toContainText(phrase)
  await page.getByRole('textbox',{name:'会话输入框'}).fill('检查这一处')
  await button(page,'发送需求').click()
  await expect(page.locator('.agent-response')).toContainText('检查这一处')
  await button(page,'完整会话').click()
  await expect(locate(page)).toBeVisible()
}

async function matched(page:Page) {
  const body=page.locator('.file-plain')
  await expect(body).toContainText('未选中的部分 A')
  await expect.poll(()=>body.evaluate(el=>{
    const range=[...CSS.highlights.get('file-source')??[]].find(r=>el.contains(r.startContainer))
    return range?.startOffset
  })).toEqual(original.lastIndexOf(phrase))
}

test('跨目录改名只找回唯一且内容相同的文件，长文恢复第二处选区，不保存正文',async({page})=>{
  await mutableFolder(page)
  await quote(page)
  await page.evaluate(({original,replacement})=>{
    const {fixture}=window as unknown as TestWindow
    fixture.files={'src/note.txt':replacement,'archive/final.txt':original}
  },{original,replacement})
  await locate(page).click()
  await matched(page)
  await expect(page.locator('.file-view-bar h2')).toHaveText('final.txt')
  await expect(page.locator('.file-note')).toContainText('archive/final.txt')
  await page.setViewportSize({width:360,height:750})
  await expect.poll(()=>page.locator('.file-plain').evaluate(el=>{
    const range=[...CSS.highlights.get('file-source')??[]][0] as Range|undefined
    if(!range)return false
    const text=range.getBoundingClientRect()
    const box=el.getBoundingClientRect()
    return text.top>=box.top&&text.bottom<=box.bottom
  })).toBe(true)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('未选中的部分 A')
  expect(await page.evaluate(()=>(window as unknown as TestWindow).fixture.reads.filter(path=>/\.env|node_modules/.test(path)))).toEqual([])
})

test('同名、同大小、同时间且选区未变也不能误开新内容，重复副本不能自动选择',async({page})=>{
  await mutableFolder(page)
  await quote(page)
  await locate(page).click()
  await matched(page)
  await page.evaluate(replacement=>{(window as unknown as TestWindow).fixture.files={'src/note.txt':replacement}},replacement)
  await locate(page).click()
  await expect(page.locator('.attachment-error')).toContainText('文件内容已更改')
  await expect(page.locator('.file-plain')).toHaveCount(0)
  await expect(button(page,'下载文件')).toHaveCount(0)
  await page.evaluate(original=>{(window as unknown as TestWindow).fixture.files={'a.txt':original,'nested/b.txt':original}},original)
  await locate(page).click()
  await expect(page.locator('.attachment-error')).toContainText('多个内容相同的文件')
  await expect(page.locator('.file-plain')).toHaveCount(0)
})

test('刷新后不自动申请权限，明确重新关联才恢复引用，旧标签失效',async({page})=>{
  await mutableFolder(page)
  await quote(page)
  await page.reload()
  await locate(page).click()
  await expect(page.locator('.attachment-error')).toContainText('重新关联原文件夹')
  expect(await page.evaluate(()=>(window as unknown as TestWindow).fixture.reads)).toEqual([])
  await button(page,'打开项目文件夹').click()
  await button(page,'关联到「稿件」').click()
  await locate(page).click()
  await matched(page)
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.file-fallback')).toContainText('目录关联或原文件已更改')
  await expect(page.locator('.file-plain')).toHaveCount(0)
  await locate(page).click()
  await matched(page)
})

test('另一同名项目不会替代原项目，定位请求中途重新关联也不会显示过时的读取结果',async({page})=>{
  await mutableFolder(page)
  await quote(page)
  const session=new URL(page.url()).hash
  await page.evaluate(()=>{(window as unknown as TestWindow).fixture.target=1})
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.new-thread')).toContainText('稿件 (2)')
  await page.evaluate(hash=>location.hash=hash,session)
  await locate(page).click()
  await matched(page)
  expect(await page.evaluate(()=>(window as unknown as TestWindow).fixture.reads)).not.toContain('1/src/note.txt')
  await button(page,'关闭文件预览').click()
  await page.evaluate(()=>{
    const {fixture}=window as unknown as TestWindow
    fixture.target=0;fixture.delay=500;fixture.reads=[]
  })
  await locate(page).click()
  await expect.poll(()=>page.evaluate(()=>(window as unknown as TestWindow).fixture.reads.length)).toBe(1)
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.attachment-error')).toContainText('目录关联已更改')
  await expect(page.locator('.file-plain')).toHaveCount(0)
})

test('示例项目浮动对话默认引用原分支文件，刷新后正文不会转为附件',async({page})=>{
  await page.goto(base+'#project/echo?section=files')
  await button(page,'CallBar.css').click()
  await button(page,'放大文件预览').click()
  await button(page,'与 Agent 对话').click()
  await page.getByRole('textbox',{name:'会话输入框'}).fill('检查样式')
  await button(page,'发送需求').click()
  await expect(page.locator('.agent-response')).toContainText('检查样式')
  await button(page,'完整会话').click()
  await expect(locate(page)).toBeVisible()
  await page.reload()
  await locate(page).click()
  await expect(page.locator('.file-plain')).toContainText('display: flex')
  await expect(page.locator('.file-info-bar')).toContainText('项目文件')
  const last=await page.evaluate(()=>JSON.parse(localStorage.getItem('workbench.v1.feedback')!).voice.at(-1))
  expect(last.referenceOrigin.folder).toMatchObject({projectId:'echo',path:'src/call/CallBar.css',branch:expect.any(String)})
  expect(JSON.stringify(last)).not.toContain('display: flex')
  expect(last.execution.source.attachmentIds).toEqual([])
})

test('待发同名附件可分别预览，移除被引用项后不按文件名改连到另一份',async({page})=>{
  await page.goto(base+'#session/voice')
  await page.locator('.compose-box input[type=file]').setInputFiles([original,replacement].map(value=>({
    name:'note.txt',mimeType:'text/plain',buffer:Buffer.from(value),
  })))
  await button(page,'预览 note.txt · 第 1 份').click()
  await expect(page.locator('.file-plain')).toContainText('未选中的部分 A')
  await button(page,'预览 note.txt · 第 2 份').click()
  await expect(page.locator('.file-plain')).toContainText('未选中的部分 B')
  await button(page,'引用文件').click()
  await button(page,'移除 note.txt · 第 2 份').click()
  await page.locator('.ref-line').getByRole('button',{name:'定位引用来源'}).click()
  await expect(page.locator('.attachment-error')).toContainText('找不到原文件')
})
