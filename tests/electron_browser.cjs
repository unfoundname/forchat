// Local, disposable fixture for the browser guest. Operates only on the test app it launched.
const path=require("node:path"),http=require("node:http"),assert=require('node:assert/strict')
const crypto=require("node:crypto")
const { _electron }=require(path.join(process.argv[2],"node_modules","playwright"))
const root=process.argv[3],pid=process.argv[4],sid=process.argv[5]
const desktop=path.resolve('apps/desktop')
let clicks=0,auth=false
const server=http.createServer((req,res)=>{
 if(req.headers.authorization)auth=true
 if(req.url==='/act')clicks++
 res.writeHead(200,{'content-type':'text/html;charset=utf-8','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'"})
 res.end(req.url==='/next'?'<h1>第二页</h1>':`<!doctype html><html lang="zh"><title>通知设置</title>
<style>body{margin:0;background:#f7f8f9;color:#28312e;font:15px/1.6 system-ui}main{padding:38px;min-height:1450px}h1{margin:0 0 24px;font-size:26px}
section{border-radius:15px;background:white;padding:26px;margin:20px 0}p{color:#636d6c}a{color:#347556}
button{background:#226444;color:white;border:0;font:600 14px system-ui;border-radius:9px;width:140px;height:44px;display:flex;gap:10px;align-items:center;justify-content:center;cursor:pointer}
input{padding:6px;width:120px}#floating{margin-top:560px}svg{width:18px;height:18px}</style>
<main><h1>通知设置</h1><section id="account"><h3>每周摘要</h3><p>每周一上午，汇总未读消息和团队动态。</p>
<button id="confirm" onclick="this.textContent='已保存';fetch('/act')"><svg viewBox="0 0 20 20"><path d="M3 10l5 5 8-10" fill="none" stroke="white" stroke-width="2"/></svg><span>保存设置</span></button></section>
<a id="next" href="/next">查看详情</a>
<div id="floating"><input type="password" value="private-sample"><textarea>private-draft</textarea><p>移动端单独控制</p></div></main></html>`)
})
const delay=ms=>new Promise(r=>setTimeout(r,ms))
const hit=(p,n)=>p.getByRole("button",{name:n,exact:true}).click()
async function main(){
 await new Promise(r=>server.listen(0,'127.0.0.1',r))
 const env={...process.env}
 for(const k of Object.keys(env))if(/FORCHAT|OPENAI|DEEPSEEK|GITHUB|ANTHROPIC|API_KEY|TOKEN|PASSWORD|ELECTRON_RUN_AS_NODE/i.test(k))delete env[k]
 Object.assign(env,{FORCHAT_DATA_DIR:root,FORCHAT_OPEN_PROJECT:pid,FORCHAT_OPEN_SESSION:sid,FORCHAT_OPEN_PAGE:'browser',
 FORCHAT_SERVER_TOKEN:crypto.randomBytes(32).toString('hex'),FORCHAT_NOTES_CONFIG:path.join(root,'notes.json'),TMP:root,TEMP:root})
 const args=['--user-data-dir='+path.join(root,'native-profile'),'--disable-background-networking']
 args.unshift(desktop)
 const app=await _electron.launch({executablePath:path.join(desktop,'node_modules','electron','dist','electron.exe'),
   cwd:desktop,args,env,timeout:40000})
 let page
 try{
  page=await app.firstWindow({timeout:30000})
  await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1200,790))
  page.setDefaultTimeout(12000)
  const failures=[]
  page.on("pageerror",err=>failures.push(err.message.slice(0,130)))
  async function state(){
   return await app.evaluate(async({BrowserWindow})=>{
     const top=BrowserWindow.getAllWindows()[0],v=top.contentView.children.find(v=>v.webContents)
     if(!v)return {}
     return {bounds:v.getBounds(),visible:v.getVisible(),url:v.webContents.getURL().split('?')[0],...await v.webContents.executeJavaScript('({picked:!!document.querySelector("[data-forchat-inspector]"),host:!!window.forchat,node:typeof require,label:document.querySelector("#confirm")?.innerText,y:scrollY})')}
   })
  }
  async function waitFor(fn,txt){
   const end=Date.now()+11000
   while(Date.now()<end){if(fn(await state()))return;await delay(100)}
   throw new Error(txt+" "+JSON.stringify(await state()))
  }
  async function point(selector,click=false){
   await app.evaluate(async({BrowserWindow},{selector,click})=>{
    const p=BrowserWindow.getAllWindows()[0].contentView.children.find(v=>v.webContents).webContents
    const pos=await p.executeJavaScript('(()=>{const b=document.querySelector('+JSON.stringify(selector)+').getBoundingClientRect();return {x:Math.floor(b.x+b.width/2),y:Math.floor(b.y+b.height/2)}})()')
    p.sendInputEvent({type:'mouseMove',...pos})
    if(click)for(const type of ['mouseDown','mouseUp'])p.sendInputEvent({type,button:'left',clickCount:1,...pos})
   },{selector,click})
  }
  const composer=page.getByRole("textbox",{name:'会话输入框'})
  await composer.fill("这个按钮间距小一点")
  await page.locator('.fc-browser-start').waitFor()
  const address=page.getByLabel('浏览地址',{exact:true})
  await address.fill('http://127.0.0.1:'+server.address().port+'/panel?draft=demo-query#sample')
  await address.press('Enter')
  await waitFor(s=>s.label==='保存设置'&&s.visible,'guest not visible')
  const first=await state()
  assert(!first.host && first.node==='undefined' && !auth)
  console.log('Rendered unframeable site, guest isolated',first)
  await hit(page,'选取元素')
  await waitFor(s=>s.picked,'picker did not start')
  await point('#confirm svg')
  await delay(150)
  await point('#confirm svg',true)
  await page.getByRole('button',{name:'查看元素引用'}).waitFor()
  assert.equal(await composer.inputValue(),'这个按钮间距小一点')
  assert.equal((await state()).label,'保存设置')
  assert.equal(clicks,0)
  await delay(300)
  await hit(page,'查看元素引用')
  const dialog=page.getByRole('dialog')
  await dialog.getByText('button#confirm',{exact:true}).waitFor()
  assert(!/demo-query|private-sample|private-draft/.test(await dialog.innerText()))
  await waitFor(s=>!s.visible,'guest covering dialog')
  await page.keyboard.press('Escape')
  await waitFor(s=>s.visible,'dialog not released')
  await hit(page,'放大预览')
  await waitFor(s=>s.bounds.width>first.bounds.width+100,'guest not expanded')
  await hit(page,'选取元素')
  await waitFor(s=>s.picked,'picker did not start in expanded mode')
  await point('#confirm span',true)
  await waitFor(s=>!s.picked,'not returned from expanded pick')
  await page.getByRole('button',{name:'收起浮动对话'}).waitFor()
  await page.locator('.fc-browser-cover').waitFor()
  await delay(250)
  await hit(page,'还原预览')
  await waitFor(s=>s.bounds.width<first.bounds.width+30,'guest not restored')
  await point('#confirm',true)
  await waitFor(s=>s.label==='已保存','click did not return')
  await waitFor(()=>clicks>0,'action request did not reach the local fixture')
  assert.equal(clicks,1)
  console.log('PASS selected control, preserved text, no page click, normal browsing restored')
  await hit(page,'选取元素')
  await waitFor(s=>s.picked,'picker unavailable')
  await app.evaluate(({BrowserWindow})=>{
    const p=BrowserWindow.getAllWindows()[0].contentView.children.find(v=>v.webContents).webContents
    p.sendInputEvent({type:'keyDown',keyCode:'Escape'})
    p.sendInputEvent({type:'keyUp',keyCode:'Escape'})
  })
  await waitFor(s=>!s.picked,'escape did not stop')
  await point('#next',true)
  await waitFor(s=>s.url?.endsWith('/next'),'link failed')
  await hit(page,'网页后退')
  await waitFor(s=>s.label==='保存设置'||s.label==='已保存','back failed')
  await hit(page,'网页前进')
  await waitFor(s=>s.url?.endsWith('/next'),'forward failed')
  assert(!auth)
  console.log('PASS Escape, links, back and forward')
  await hit(page,'新建预览标签页')
  await waitFor(s=>!s.visible,'hidden tab has a visible guest')
  await page.getByRole('tab',{name:'浏览器',exact:true}).first().click()
  await waitFor(s=>s.visible&&s.url?.endsWith('/next'),'failed to restore tab')
  assert.deepEqual(failures,[])
  console.log('PASS tab state')
 }finally{
  await app.close()
 }
}
main().catch(e=>{console.error(String(e).slice(0,740));process.exitCode=1}).finally(()=>server.close())
