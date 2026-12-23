import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const input=(p:Page)=>p.getByLabel('会话输入框',{exact:true})
const tabs=(p:Page)=>p.locator('.preview-desk [role=tab]')
const visible=(p:Page,on:boolean)=>p.evaluate(value=>{
  Object.defineProperties(document,{hidden:{configurable:true,value:!value},
    visibilityState:{configurable:true,value:value?'visible':'hidden'}})
  document.dispatchEvent(new Event('visibilitychange'))
},on)

test('桌面原生标题栏及同一项目共享标签、宽度、文件位置，跨项目和会话各自恢复',async({page})=>{
  const text='只属于星港的报告内容\n'+'核对项目文件的阅读位置。\n'.repeat(180)
  const h=await hostFixture(page,{api:r=>r.path==='/projects/alpha/repository-file'?
    {body:text,headers:{'content-type':'text/plain'}}:undefined})
  await h.goto('?project=alpha&page=files')
  await expect(page.locator('.window-actions')).toHaveCount(0)
  const caption=await page.locator('.caption').evaluate(el=>({
    height:el.getBoundingClientRect().height,reserve:parseFloat(getComputedStyle(el).paddingRight),
    region:getComputedStyle(el).getPropertyValue('-webkit-app-region'),
  }))
  expect(caption.height).toBeGreaterThanOrEqual(36)
  expect(caption.reserve).toBeGreaterThanOrEqual(138)
  expect(caption.region).toBe('drag')
  await button(page,'README.md').click()
  const report=page.locator('.file-plain:visible')
  await expect(report).toContainText('只属于星港的报告内容')
  await input(page).fill('会话 A 私有草稿')
  const split=page.getByRole('separator',{name:'调整预览宽度'})
  await split.press('ArrowLeft')
  const width=await split.getAttribute('aria-valuenow')
  await report.evaluate(el=>el.scrollTop=870)
  await button(page,'通知修订').click()
  await expect(input(page)).toHaveValue('')
  await expect(tabs(page)).toHaveText(['项目文件','README.md'])
  await expect.poll(()=>report.evaluate(el=>el.scrollTop)).toBeCloseTo(870,0)
  await input(page).fill('会话 B 的输入')
  await button(page,'山谷项目').click()
  await button(page,'文档归档').click()
  await expect(tabs(page)).toHaveCount(0)
  await expect(input(page)).toHaveValue('')
  await button(page,'星港项目').click()
  await button(page,'首页调整').click()
  await expect(input(page)).toHaveValue('会话 A 私有草稿')
  await expect(split).toHaveAttribute('aria-valuenow',width!)
  await expect.poll(()=>report.evaluate(el=>el.scrollTop)).toBeCloseTo(870,0)
  await expect(tabs(page)).toHaveCount(2)
  await button(page,'放大预览').click()
  await button(page,'与 Agent 对话').click()
  await expect(input(page)).toBeVisible()
  await expect(input(page)).toHaveValue('会话 A 私有草稿')
  await button(page,'收起浮动对话').click()
  await button(page,'还原预览').click()
  await button(page,'通知修订').click()
  await expect(input(page)).toHaveValue('会话 B 的输入')
  const stored=await page.evaluate(async()=>({
    keys:[...Object.keys(localStorage),...Object.keys(sessionStorage)],
    content:JSON.stringify([localStorage,sessionStorage]),db:await indexedDB.databases(),
  }))
  expect(stored.keys.every(k=>k.startsWith('forchat.ui.v1.'))).toBe(true)
  expect(stored.content).not.toMatch(/会话 A 私有草稿|会话 B 的输入|只属于星港|README.md/)
  expect(stored.db).toEqual([])
  expect(h.requests.every(r=>r.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('Windows 窗口控制跟随明暗主题与系统最大化状态，标题栏可拖动且按钮热区可点击',async({page})=>{
  const h=await hostFixture(page,{electron:false})
  await page.emulateMedia({colorScheme:'light'})
  await page.addInitScript(()=>{
    const calls:string[]=[]
    let listener:((value:boolean)=>void)|undefined
    Object.assign(window,{captionCalls:calls,restoreWindow:()=>listener?.(false)})
    Object.defineProperty(window,'forchat',{value:{isElectron:true,windowControls:{
      minimize:async()=>{calls.push('minimize')},close:async()=>{calls.push('close')},
      toggleMaximize:async()=>{calls.push('toggle');listener?.(true)},
      onMaximized(fn:(value:boolean)=>void) {listener=fn;fn(false);return ()=>{listener=undefined}},
    }}})
  })
  await h.goto('?project=alpha&session=session-a')
  const controls=page.getByRole('group',{name:'窗口控制'})
  await expect(controls.getByRole('button')).toHaveCount(3)
  const style=async(name:string)=>button(page,name).evaluate(el=>{
    const s=getComputedStyle(el)
    return {color:s.color,bg:s.backgroundColor,radius:s.borderRadius,width:s.width,height:s.height,
      region:s.getPropertyValue('-webkit-app-region')}
  })
  const themes=[]
  for(const mode of ['light','dark']){
    if(mode==='dark')await button(page,'切换深色').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme',mode)
    await button(page,'收起侧栏').hover()
    const hover=await style('收起侧栏')
    expect(hover.region).toBe('no-drag')
    const rest=await style('最小化')
    expect(rest.bg).not.toBe(hover.bg)
    for(const name of ['最小化','最大化','关闭窗口']){
      await button(page,name).hover()
      expect(await style(name)).toEqual(hover)
    }
    themes.push({hover,rest})
  }
  expect(themes[1].hover.bg).not.toBe(themes[0].hover.bg)
  expect(themes[1].rest.color).not.toBe(themes[0].rest.color)
  await button(page,'最大化').click()
  await expect(button(page,'还原窗口')).toBeVisible()
  await page.evaluate(()=>(window as any).restoreWindow())
  await expect(button(page,'最大化')).toBeVisible()
  await page.setViewportSize({width:620,height:540})
  await button(page,'新建工作区标签页').click()
  const layout=await page.locator('.caption').evaluate(el=>({
    region:getComputedStyle(el).getPropertyValue('-webkit-app-region'),
    space:getComputedStyle(el).paddingRight,overflow:el.scrollWidth-el.clientWidth,
  }))
  expect(layout).toEqual({region:'drag',space:'0px',overflow:0})
  await button(page,'最小化').click()
  await button(page,'关闭窗口').click()
  expect(await page.evaluate(()=>(window as any).captionCalls)).toEqual(['toggle','minimize','close'])
  await expect(page.locator('.restore-screen')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
})

test('真实模式 HTML 默认源码，静态预览可引用元素，不能导航、执行脚本或调用窗口桥',async({page})=>{
  const name='浏览 测试 #1.html'
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/projects/alpha/repository')return {json:{entries:[{kind:'file',name,size:220}]}}
    if(r.path==='/projects/alpha/repository-file'&&r.query.get('path')===name)return {
      headers:{'content-type':'text/html'},body:'<h1>交付预览</h1><script>window.forchat.openProjectFolder("alpha")</script><img src="https://invalid.test/leak">'}
  }})
  await h.goto('?project=alpha&page=files')
  await button(page,name).click()
  await expect(page.locator('.file-plain')).toContainText('window.forchat.openProjectFolder')
  await expect(page.locator('iframe,webview')).toHaveCount(0)
  await button(page,'网页预览').click()
  const frame=page.frameLocator('iframe[title="静态网页预览"]')
  await expect(frame.locator('h1')).toHaveText('交付预览')
  await expect(frame.locator('script,img[src],iframe,link')).toHaveCount(0)
  await button(page,'选取元素').click()
  await frame.locator('h1').click()
  await button(page,'查看元素引用').click()
  await expect(page.getByRole('dialog')).toContainText(name)
  await expect(page.getByRole('dialog').locator('code').first()).toHaveText('body > h1')
  const copy=button(page,'复制定位路径')
  await expect(copy).toBeVisible()
  expect(await copy.evaluate(el=>el.clientWidth>=el.scrollWidth&&el.clientWidth>72)).toBe(true)
  expect(await page.getByRole('dialog').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
  await page.setViewportSize({width:390,height:664})
  expect(await page.getByRole('dialog').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
  await page.setViewportSize({width:1366,height:768})
  await page.keyboard.press('Escape')
  await button(page,'取消引用').click()
  await button(page,'查看原文').click()
  await expect(page.locator('.file-plain')).toContainText('window.forchat.openProjectFolder')
  expect(h.opened).toEqual([])
  expect(h.unexpected).toEqual([])
})

test('启动后空归档不作为新会话出现，归档中有内容后重新可见',async({page})=>{
  const h=await hostFixture(page)
  await h.goto('?project=alpha')
  await expect(page.locator('.thread')).toContainText('星港首页')
  await input(page).fill('调整标题的字号')
  await button(page,'发送需求').click()
  await expect(page.locator('.live-graph [data-instance]')).toHaveCount(1)
  const stored=h.sessions.find(s=>s.id==='session-archive')!
  expect(stored).toBeTruthy()
  const archived=page.locator('.sidebar .project-run').filter({hasText:stored.title})
  await expect(archived).toHaveCount(0)
  await expect(page.locator('.host-run-link')).toHaveCount(1)
  await expect(page.locator('.session-head h1')).toHaveText('首页调整')
  stored.messages.push({role:'user',id:'m-000000009999',text:'归档会话自己的讨论',created_at:1797199200})
  await visible(page,false);await visible(page,true)
  await expect(archived).toHaveCount(1)
  expect(h.unexpected).toEqual([])
})

test('工作区自动同步串行、隐藏暂停、无常驻刷新入口，恢复时不丢失正在输入的草稿',async({page})=>{
  let release!:()=>void
  const slow=new Promise<void>(res=>{release=res})
  let calls=0,inFlight=0,peak=0
  const h=await hostFixture(page,{api:async r=>{
    if(r.path!=='/workspace')return
    peak=Math.max(peak,++inFlight)
    try{if(++calls===2)await slow}finally{inFlight--}
  }})
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')})
  await h.goto('?project=alpha')
  await expect(page.locator('.thread')).toContainText('星港首页')
  await input(page).fill('当前草稿不应受后台同步影响')
  await page.clock.pauseAt(new Date('2026-01-01T00:00:02Z'))
  try{
    await page.clock.fastForward(3500)
    await expect.poll(()=>calls).toBe(2)
    await page.clock.fastForward(12000)
    expect(calls).toBe(2)
    expect(peak).toBe(1)
    await visible(page,false)
  }finally{release()}
  await page.clock.fastForward(65000)
  expect(calls).toBe(2)
  await visible(page,true)
  await expect.poll(()=>calls).toBe(3)
  await expect(input(page)).toHaveValue('当前草稿不应受后台同步影响')
  await expect(page.locator('.lucide-refresh-cw,.lucide-refresh-ccw,button[title*="刷新"],button[aria-label*="刷新"]')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
})
