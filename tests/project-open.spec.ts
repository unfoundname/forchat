import { expect, test, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

const url=pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string) => page.getByRole('button',{name,exact:true})

// Fake browser handles exercise permission boundaries without requesting native access.
async function nativePicker(page:Page) {
  await page.addInitScript(()=>{
    const events:string[]=[]
    function directory(name:string,items:object[]){
      return {kind:'directory',name, async *values(){
        events.push('list:'+name)
        yield* items
      }, async queryPermission(){return 'granted'}, async isSameEntry(other:unknown){return other===this}}
    }
    const file=(name:string)=>({kind:'file',name,async getFile(){
      events.push('read:'+name)
      return new File(['LOCAL_PREVIEW_ONLY'],name,{type:'text/plain'})
    }})
    const root=directory('新项目文件夹',[
      directory('src',[file('页面.tsx'),file('.env.local')]), directory('空目录',[]),
      directory('.git',[]), directory('node_modules',[]), file('secrets.json'),
      file('id_rsa'),file('signing.key'),file('README.md'),
    ])
    const fallback=directory('回声通讯',[])
    let calls=0
    Object.assign(window,{directoryEvents:events,showDirectoryPicker:async (options:{mode:string})=>{
      if (options.mode!=='read') throw new Error('unexpected write request')
      events.push('pick')
      return ++calls>2 ? fallback : root
    }})
  })
}

async function events(page:Page){
  return page.evaluate(()=>(window as Window & {directoryEvents:string[]}).directoryEvents)
}

test('主动选择实体目录后自动进入首个会话，目录与文件只在打开时读取',async ({page})=>{
  await nativePicker(page)
  await page.goto(url)
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.session-head')).toContainText('新项目文件夹')
  const sessionURL=page.url()
  await expect(page.locator('.new-thread')).toBeVisible()
  await button(page,'打开项目文件夹').click()
  await expect(page).toHaveURL(sessionURL)
  await expect(button(page,'新项目文件夹')).toHaveCount(1)
  expect(await events(page)).toEqual(['pick','pick'])
  await button(page,'新项目文件夹').click()
  await expect(page.locator('.directory-row')).toHaveCount(3)
  await button(page,'src').click()
  await expect(button(page,'页面.tsx')).toBeVisible()
  expect(await events(page)).toEqual(['pick','pick','list:新项目文件夹','list:src'])
  await button(page,'页面.tsx').click()
  await expect(page.locator('.file-plain')).toContainText('LOCAL_PREVIEW_ONLY')
  expect(await events(page)).toContain('read:页面.tsx')
  expect(await page.evaluate(()=>JSON.stringify(localStorage))).not.toContain('LOCAL_PREVIEW_ONLY')
  await button(page,'关闭文件预览').click()
  await button(page,'空目录').click()
  await expect(page.locator('.directory-tree')).toContainText('没有可显示的文件')
  await page.reload()
  await expect(button(page,'重新关联文件夹')).toBeVisible()
  expect(await events(page)).toEqual([])
  await button(page,'重新关联文件夹').click()
  await expect(page.getByRole('group',{name:'文件夹关联'})).toContainText('已有同名项目')
  expect(await events(page)).toEqual(['pick'])
  await button(page,'关联到「新项目文件夹」').click()
  await expect(button(page,'README.md')).toBeVisible()
  await button(page,'Git').click()
  await expect(page.locator('.folder-message')).toContainText('尚未连接本机 Git')
  await button(page,'查看文件').click()
  await button(page,'断开').click()
  await expect(button(page,'重新关联文件夹')).toBeVisible()
})

test('取消与无权限都不新增项目，只有真正选到目录后才创建',async ({page})=>{
  await page.addInitScript(()=>{
    let cancelled=false
    Object.assign(window,{showDirectoryPicker:async ()=>{
      if (!cancelled) {
        cancelled=true
        throw new DOMException('dismiss','AbortError')
      }
      throw new DOMException('denied','NotAllowedError')
    }})
  })
  await page.goto(url)
  const count=await page.locator('.folder-name').count()
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('dialog')).toHaveCount(0)
  await button(page,'打开项目文件夹').click()
  await expect(page.getByRole('alert')).toContainText('无法访问')
  await expect(page.locator('dialog')).toHaveCount(0)
  await button(page,'关闭文件夹提示').click()
  await expect(page.locator('.folder-name')).toHaveCount(count)
  await expect(page).toHaveURL(url)
})

test('兼容目录输入只索引选择的测试文件，同名目录需用户明确关联',async ({page},info)=>{
  const fixture=info.outputPath('PaperDemo')
  await mkdir(join(fixture,'notes'),{recursive:true})
  await writeFile(join(fixture,'notes','draft.md'),'This text stays in the file.')
  await writeFile(join(fixture,'.env'),'PRIVATE_FIXTURE')
  await page.addInitScript(()=>{Object.defineProperty(window,'showDirectoryPicker',{value:undefined})})
  await page.goto(url)
  async function choose() {
    const picker=page.waitForEvent('filechooser')
    await button(page,'打开项目文件夹').click()
    await (await picker).setFiles(fixture)
  }
  await choose()
  await expect(page.locator('.new-thread')).toContainText('PaperDemo')
  await button(page,'PaperDemo').click()
  await button(page,'notes').click()
  await button(page,'draft.md').click()
  await expect(page.locator('.file-plain, .file-report')).toContainText('This text stays in the file.')
  await expect(page.locator('.directory-tree')).not.toContainText('.env')
  await choose()
  await expect(page.getByRole('group',{name:'文件夹关联'})).toContainText('已有同名项目')
  await expect(page.locator('dialog')).toHaveCount(0)
  await button(page,'关联到「PaperDemo」').click()
  await expect(page.locator('.new-thread')).toContainText('PaperDemo')
  await expect(button(page,'PaperDemo')).toHaveCount(1)
})

test('已有项目的示例文件、会话附件及工作产物分别查看',async ({page})=>{
  await page.goto(url+'#project/echo?section=files')
  await expect(button(page,'src')).toHaveAttribute('aria-expanded','true')
  await expect(button(page,'CallBar.tsx')).toBeVisible()
  await button(page,'收起全部目录').click()
  await expect(button(page,'CallBar.tsx')).not.toBeVisible()
  const filter = page.getByRole('textbox',{name:'筛选文件'})
  await filter.fill('src/call/CallBar')
  await expect(page.locator('.directory-tree .directory-row')).toHaveCount(2)
  await button(page,'清空文件筛选').click()
  await button(page,'src').click()
  await button(page,'call').click()
  await button(page,'CallBar.tsx').click()
  await expect(page.locator('.file-plain')).toContainText('CallBar')
  await button(page,'关闭文件预览').click()
  await page.locator('.project-file-controls button').filter({hasText:'会话附件'}).click()
  await expect(page.locator('.folder-message')).toContainText('还没有发送过附件')
  await page.locator('.project-file-controls button').filter({hasText:'工作产物'}).click()
  const search = page.getByRole('textbox',{name:'筛选文件'})
  await search.fill('前端开发 通话面板')
  await expect(page.locator('.saved-file')).toHaveCount(1)
  await expect(page.locator('.saved-file')).toContainText('Markdown')
  await button(page,'清空文件筛选').click()
  await page.locator('.saved-file').first().click()
  await expect(page.locator('.file-plain, .file-report')).toBeVisible()
  for (const [width,height] of [[1280,720],[870,740],[390,844],[320,640]]) {
    await page.setViewportSize({width,height})
    expect(await page.evaluate(()=>['.project-tabs','.project-files','.project-file-controls'].filter(s=>{
      const node = document.querySelector(s)!
      return node.scrollWidth>node.clientWidth+2
    }))).toEqual([])
  }
})

test('新建项目里的真实会话附件只列一次，生成的简报和附件都能重新打开',async ({page})=>{
  await nativePicker(page)
  await page.goto(url)
  await button(page,'打开项目文件夹').click()
  await page.getByLabel('选择附件',{exact:true}).setInputFiles({
    name:'brief.txt',mimeType:'text/plain',buffer:Buffer.from('one local attachment'),
  })
  await expect(page.locator('.attachment-open')).toBeVisible()
  await page.getByRole('textbox',{name:'会话输入框'}).fill('请为联系人加上备注名')
  await button(page,'发送需求').click()
  await button(page,'打开项目 新项目文件夹').click()
  await expect(page.locator('.repo-title h1')).toHaveText('新项目文件夹')
  await page.locator('.project-tabs button').filter({hasText:'文件'}).click()
  await page.locator('.project-file-controls button').filter({hasText:'会话附件'}).click()
  await expect(page.locator('.saved-file')).toHaveCount(1)
  await page.locator('.saved-file').click()
  await expect(page.locator('.file-plain')).toContainText('one local attachment')
  await page.locator('.project-file-controls button').filter({hasText:'工作产物'}).click()
  await page.locator('.saved-file').filter({hasText:'需求简报.md'}).first().click()
  await expect(page.locator('.file-plain, .file-report')).toContainText('brief.txt')
})

test('同名但句柄明确不同的目录不能覆盖已有项目，可独立打开',async ({page})=>{
  await page.addInitScript(()=>{
    const roots=['A.txt','B.txt'].map(name=>({
      name:'相同名称', kind:'directory',
      async queryPermission(){return 'granted'},
      async isSameEntry(other:unknown){return other===this},
      async *values(){yield {kind:'file',name,async getFile(){return new File([name],name)}}},
    }))
    Object.assign(window,{showDirectoryPicker:async()=>roots.shift()})
  })
  await page.goto(url)
  await button(page,'打开项目文件夹').click()
  await button(page,'相同名称').click()
  await expect(button(page,'A.txt')).toBeVisible()
  await button(page,'重新关联').click()
  await expect(page.getByRole('group',{name:'文件夹关联'})).toContainText('所选文件夹与原目录不同')
  await expect(button(page,'关联到「相同名称」')).toHaveCount(0)
  await expect(button(page,'B.txt')).toHaveCount(0)
  await expect(button(page,'A.txt')).toBeVisible()
  await expect(page.locator('dialog')).toHaveCount(0)
  await button(page,'作为新项目打开').click()
  await expect(page.locator('.new-thread')).toContainText('相同名称 (2)')
  await button(page,'相同名称 (2)').click()
  await expect(button(page,'B.txt')).toBeVisible()
  await expect(button(page,'A.txt')).toHaveCount(0)
  await button(page,'相同名称').click()
  await expect(button(page,'A.txt')).toBeVisible()
})

