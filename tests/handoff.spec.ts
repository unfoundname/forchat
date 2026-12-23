import { test,expect,type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

const base=pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const input=(page:Page)=>page.getByRole('textbox',{name:'会话输入框'})
const dropFile=async(page:Page,method:'drop'|'paste',name:string,body:string)=>{
  const editor=input(page)
  await editor.evaluate((target,{method,name,body})=>{
    const list=new DataTransfer()
    list.items.add(new File([body],name,{type:'text/plain'}))
    target.dispatchEvent(method==='drop'
      ?new DragEvent('drop',{dataTransfer:list,bubbles:true,cancelable:true})
      :new ClipboardEvent('paste',{clipboardData:list,bubbles:true,cancelable:true}))
  },{method,name,body})
}

test('附件草稿支持拖放、粘贴、移除、重载，发送后可下载并再次引用',async({page})=>{
  await page.goto(base+'#project/echo')
  await button(page,'新建项目会话').click()
  await dropFile(page,'drop','需求示例.txt','输入要保留全部原始内容')
  await expect(button(page,'移除 需求示例.txt')).toBeVisible()
  await dropFile(page,'paste','补充.txt','附加内容')
  await expect(button(page,'移除 补充.txt')).toBeVisible()
  await button(page,'移除 补充.txt').click()
  await page.reload()
  await expect(button(page,'移除 需求示例.txt')).toBeVisible()
  await expect(button(page,'移除 补充.txt')).toHaveCount(0)
  await input(page).fill('提供消息翻译')
  await button(page,'发送需求').click()
  await expect(button(page,'移除 需求示例.txt')).toHaveCount(0)
  await page.reload()
  await button(page,'会话文件').click()
  await button(page,'预览 需求示例.txt').click()
  await expect(page.locator('.file-plain')).toHaveText('输入要保留全部原始内容')
  const wait=page.waitForEvent('download')
  await button(page,'下载文件').click()
  expect((await wait).suggestedFilename()).toBe('需求示例.txt')
  await button(page,'引用文件').click()
  await input(page).fill('参考这份说明重新整理')
  await button(page,'发送需求').click()
  await page.locator('.turn').last().locator('.run-summary').click()
  await expect(page.locator('.turn').last().locator('.submitted')).toContainText('需求示例.txt')
  const metadata=await page.evaluate(()=>localStorage.getItem('workbench.v1.feedback')!)
  expect(metadata).not.toContain('输入要保留全部原始内容')
  const [one,two]=Object.values(JSON.parse(metadata) as Record<string,any[]>)[0]
  expect(one.execution.source.messageId).toBe(one.id)
  expect(two.execution.source.attachmentIds).toEqual([one.attachments[0].id])
  expect(one.execution.projectId).toBe('echo')
  expect(one.execution.workflowVersion).toBeTruthy()
})

test('空文件阻止提交，预览专用附件不会下发给 Worker',async({page})=>{
  await page.goto(base+'#session/voice')
  await dropFile(page,'drop','空白.txt','   ')
  await expect(page.locator('.attachment-error')).toContainText('空')
  await page.getByLabel('选择附件',{exact:true}).setInputFiles({name:'资料.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4')})
  await expect(page.locator('.compose-box .attachment-info')).toContainText('仅预览')
  await button(page,'发送需求').click()
  await expect(page.locator('.turn .sample-answer')).toContainText('本机')
  await expect(page.locator('.turn .dispatch-event')).toHaveCount(0)
})

test('模拟派发跨页面和刷新可恢复，完成后支持反馈、新一轮重做和验收', async({page})=>{
  await page.clock.install()
  await page.goto(base+'#project/echo')
  await button(page,'新建项目会话').click()
  await input(page).fill('给联系人增加备注名')
  await button(page,'发送需求').click()
  await expect(page.locator('.run-summary')).toContainText('运行中')
  await expect(button(page,'验收通过')).toHaveCount(0)
  await button(page,'全局调度').click()
  await expect(page.locator('.run-button').first()).toContainText('增加备注名')
  await expect(page.locator('.run-picker')).toContainText('增加备注名')
  await page.clock.fastForward(44000)
  await page.reload()
  await page.locator('.tab-review').click()
  await page.locator('.run-button').filter({hasText:'给联系人增加备注名'}).click()
  await expect(page.locator('.submitted-files')).toContainText('最终交付')
  await button(page,'放大预览').click()
  await button(page,'提出修改').click()
  await expect(input(page)).toBeFocused()
  await input(page).fill('把备注名按钮放大一点')
  await button(page,'发送需求').click()
  await expect(page.locator('.turn').first().locator('.run-summary')).toContainText('已反馈')
  await expect(page.locator('.turn').last().locator('.revision-jump')).toContainText('给联系人增加备注名')
  await expect(button(page,'验收通过')).toHaveCount(0)
  await page.clock.fastForward(44000)
  await button(page,'验收通过').click()
  await expect(page.locator('.preview-bar')).toContainText('已验收')
  await expect(page.locator('.preview-desk')).toHaveAttribute('data-expanded','true')
  await button(page,'还原预览').click()
  await button(page,'全局调度').click()
  await page.locator('.tab-done').click()
  await expect(page.locator('.run-line').filter({hasText:'把备注名按钮放大一点'})).toHaveCount(1)
})

test('主动点击待验收结果时忽略自动打开预览偏好',async({page})=>{
  await page.goto(base)
  await button(page,'设置').click()
  await page.getByRole('dialog').getByText('会话',{exact:true}).click()
  await page.getByRole('switch',{name:'进入会话时打开交付物'}).click()
  await button(page,'关闭对话框').click()
  await page.locator('.tab-review').click()
  await page.locator('.run-button').first().click()
  await expect(button(page,'验收通过')).toBeVisible()
})

test('同一轮并行审查分开显示，交付替换进度且报告可定位到实际派发者',async({page})=>{
  await page.clock.install()
  await page.goto(base+'#project/echo')
  await button(page,'新建项目会话').click()
  await input(page).fill('给联系人增加备注名，列表、语音通话和详情页要同步更新。')
  await button(page,'发送需求').click()
  await expect(page.locator('.run-progress')).toContainText('等待上级派发')
  await page.clock.fastForward(44000)
  await expect(page.locator('.reading')).toContainText('联系人备注方案')
  await expect(page.locator('.reading')).not.toContainText('等待上级派发')
  await expect(page.locator('.reading section')).toHaveCount(4)
  await button(page,'会话文件').click()
  const names=await page.locator('.cf-entry b').filter({hasText:'审查变更边界'}).allInnerTexts()
  expect(new Set(names).size).toBe(3)
  await button(page,'定位 Worker 审查变更边界 · 后端开发.md').click()
  await expect(page.locator('.details h3')).toContainText('后端开发')
  await expect(page.locator('#instruction')).toContainText('接续后端开发')
})

test('两个窗口打开同名项目且先后发送附件，刷新后项目身份、会话和文件依然隔离',async({page,context})=>{
  const other=await context.newPage()
  for(const tab of [page,other]) {
    await tab.addInitScript(()=>Object.assign(window,{showDirectoryPicker:async()=>({
      kind:'directory',name:'Same',async *values(){},isSameEntry:async()=>false,
    })}))
    await tab.goto(base)
  }
  await button(page,'打开项目文件夹').click()
  await expect(page.locator('.new-thread')).toContainText('Same')
  await dropFile(page,'paste','from-A.txt','窗口 A 的附件')
  await expect(button(page,'移除 from-A.txt')).toBeVisible()
  await button(page,'发送需求').click()
  await expect(button(other,'Same')).toBeVisible()
  await button(other,'打开项目文件夹').click()
  await button(other,'作为新项目打开').click()
  await expect(other.locator('.new-thread')).toContainText('Same (2)')
  await dropFile(other,'paste','from-B.txt','窗口 B 的附件')
  await expect(button(other,'移除 from-B.txt')).toBeVisible()
  await button(other,'发送需求').click()
  for(const [tab,folder,file] of [[page,'Same','from-A.txt'],[other,'Same (2)','from-B.txt']] as const) {
    await tab.reload()
    await button(tab,folder).click()
    await button(tab,'文件').click()
    await tab.locator('.project-file-controls button').filter({hasText:'会话附件'}).click()
    await expect(tab.locator('.saved-file')).toHaveCount(1)
    await expect(tab.locator('.saved-file')).toContainText(file)
    await expect(tab.locator('.folder-name').filter({hasText:'Same'})).toHaveCount(2)
  }
})

test('发送写入失败时草稿可直接重试且不重复下发',async({page})=>{
  await page.goto(base+'#project/echo')
  await button(page,'新建项目会话').click()
  await input(page).fill('给联系人增加备注名')
  await dropFile(page,'paste','备注说明.txt','我的备注')
  await expect(button(page,'移除 备注说明.txt')).toBeVisible()
  await page.evaluate(()=>{
    const save=Storage.prototype.setItem
    Storage.prototype.setItem=function(key,value){
      if(key==='workbench.v1.feedback'){
        Storage.prototype.setItem=save
        throw new DOMException('quota','QuotaExceededError')
      }
      return save.call(this,key,value)
    }
  })
  await button(page,'发送需求').click()
  await expect(page.getByRole('alert')).toContainText('草稿和附件仍保留')
  await expect(input(page)).toHaveValue('给联系人增加备注名')
  await expect(button(page,'移除 备注说明.txt')).toBeVisible()
  await button(page,'发送需求').click()
  await expect(page.locator('.turn .dispatch-event')).toHaveCount(1)
  await page.reload()
  await expect(page.locator('.turn .dispatch-event')).toHaveCount(1)
  await expect(button(page,'预览 备注说明.txt')).toBeVisible()
})

test('刷新后的草稿若缺失文件内容，不能派发残缺需求',async({page})=>{
  await page.goto(base+'#project/echo')
  await button(page,'新建项目会话').click()
  await input(page).fill('实现联系人备注')
  await dropFile(page,'drop','需求原文.txt','列表显示联系人备注。')
  await expect(button(page,'移除 需求原文.txt')).toBeVisible()
  await page.evaluate(()=>new Promise<void>((resolve,reject)=>{
    const request=indexedDB.open('workbench.attachments')
    request.onerror=()=>reject(request.error)
    request.onsuccess=()=>{
      const db=request.result
      const tx=db.transaction('content','readwrite')
      tx.objectStore('content').clear()
      tx.oncomplete=()=>{db.close();resolve()}
    }
  }))
  await page.reload()
  await button(page,'发送需求').click()
  await expect(page.getByRole('alert')).toContainText('未找到附件')
  await expect(page.locator('.turn')).toHaveCount(0)
  await expect(input(page)).toHaveValue('实现联系人备注')
  await button(page,'移除 需求原文.txt').click()
  await button(page,'发送需求').click()
  await expect(page.locator('.turn .dispatch-event')).toHaveCount(1)
})

