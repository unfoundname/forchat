import {expect,test,type Page} from 'playwright/test'
import {pathToFileURL} from 'node:url'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
const launch=async(page:Page,small=false)=>{
  await page.setViewportSize(small?{width:320,height:710}:{width:1310,height:840})
  await page.addInitScript(small=>{
    localStorage.setItem('workbench.v1.appearance',JSON.stringify({theme:small?'dark':'light'}))
    const records=['first','second'].map((id,index)=>{
      const paragraphs=Array.from({length:55},(_,n)=>({
        title:n===10||n===38?'角色分工':'章节 '+(n+1),
        text:'两位编辑同时标注草稿，消息同步过程需要保留来源。'.repeat(n===38?150:3)
          +(n===10||n===38?(index?'窄屏适配':'旧稿描述'):'')+(n===38?'最后一段命中':'')
      }))
      if(index===1)paragraphs.splice(45,1)
      const run={id,project:'研究笔记',projectId:'notes',sessionId:'sources',requestId:id,
        title:'报告 '+id,workflowId:'literature',workflow:'文献整理',elapsed:0,status:'running',
        submittedAt:Date.now()-200000+index*55000,
        sample:{request:'校对报告',reply:'已交付',artifactTitle:'长篇报告 '+id,paragraphs},
        workers:[{id:id+'-root',task:'校对',name:'主控',instruction:'检查章节',state:'running',action:'校对',glyph:'control'}]}
      return {id,runId:id,execution:run,body:'校对报告'}
    })
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({sources:records}))
  },small)
  await page.goto(base+'#project/notes?section=artifacts&compare=first%2Csecond')
  await expect(page.locator('.dm-head')).toHaveCount(2)
}

test('逐处定位长文的同名节及缺失段，不改变反馈目标，返回与重载恢复段内位置',async({page})=>{
  await launch(page)
  const scroll=page.locator('.dm-scroll')
  const selected=page.locator('.dm-head[aria-pressed=true]')
  const at=()=>scroll.evaluate(el=>el.scrollTop)
  const located=page.locator('[data-located]').last()
  await button(page,'下一处差异').click()
  await expect(located).toHaveAttribute('data-field','角色分工')
  await expect(located).toBeInViewport()
  await page.keyboard.press('F7')
  await expect(located).toHaveAttribute('data-field','角色分工 · 2')
  await button(page,'下一处差异').click()
  await expect(located).toContainText('此版已移除')
  await expect(selected).toHaveAttribute('data-run-id','second')
  await page.keyboard.press('Shift+F7')
  await expect(located).toHaveAttribute('data-field','角色分工 · 2')
  await scroll.evaluate(el=>{el.scrollTop+=470})
  const old=await at()
  expect(old).toBeGreaterThan(1500)
  await button(page,'来源会话').click()
  await expect(page.locator('.session-head')).toBeVisible()
  await button(page,'后退').click()
  await expect.poll(at).toBeCloseTo(old,0)
  await page.reload()
  await expect.poll(at).toBeCloseTo(old,0)
  expect(await page.evaluate(()=>JSON.stringify(sessionStorage))).not.toContain('角色分工')
})

test('窄屏深色搜索标题和长段落，Enter 前不滚动，Esc 收起且不篡改草稿',async({page})=>{
  await launch(page,true)
  const scroll=page.locator('.dm-scroll')
  await page.getByLabel('版本修改要求').fill('仅属于新版')
  await scroll.focus()
  await page.keyboard.press('Control+f')
  const input=page.getByRole('searchbox',{name:'查找章节或正文'})
  await expect(input).toBeFocused()
  await input.fill('角色分工')
  await expect(page.locator('.dm-finder')).toContainText('2 项匹配')
  expect(await scroll.evaluate(el=>el.scrollTop)).toBe(0)
  await input.press('Shift+Enter')
  await expect(page.locator('[data-located]').last()).toHaveAttribute('data-field','角色分工 · 2')
  await input.fill('最后一段命中')
  await input.press('Enter')
  await expect(page.locator('.dm-cell[data-active=true] .dm-match')).toBeInViewport()
  await input.fill('旧稿描述')
  await input.press('Enter')
  await expect(input).toBeFocused()
  await expect(page.getByLabel('版本修改要求')).toHaveValue('仅属于新版')
  await button(page,'查看 V1').click()
  await expect(page.locator('.dm-head').first()).toHaveAttribute('aria-pressed','true')
  await input.fill('不存在[(')
  await expect(page.locator('.dm-finder')).toContainText('无匹配')
  expect(await page.locator('.dr-toolbar').evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  await input.press('Escape')
  await expect(input).toHaveCount(0)
  await expect(button(page,'搜索交付内容')).toBeFocused()
})
