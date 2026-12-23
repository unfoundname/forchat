import {test,expect,type Page} from 'playwright/test'
import {createHash} from 'node:crypto'
import {compareVersions,readVersions} from '../src/forchat/delivery/versions'
import {hostFixture} from './helpers/hostFixture'

const button=(p:Page,name:string)=>p.getByRole('button',{name,exact:true})
const summary='第三轮归档完成，等待资料核对。'
const body='山谷交付说明'
const sha=createHash('sha256').update(body).digest('hex')
const runId='run-beta'
const path='workspace/批注和目录/说明 #1.txt'
const encoded=path.split('/').map(encodeURIComponent).join('/')
const route='?project=beta&page=delivery&run=run-beta'
const graph={
  revision:'graph.3',finished:true,executor_status:'done',
  nodes:[
    {id:'root',name:'主控',task:'山谷文档',template:'root',parent:null,status:'done',delivery:1},
    {id:'child',name:'核对',task:'核对文档',template:'check',parent:'root',status:'done',delivery:3},
  ],
  timeline:[],edges:[],
  delivery:{
    root:'root',summary,verdict:'PASS',manifests:[],
    checks:[{worker:'root',number:1,status:'signed',names:['核对项目名称'],files:{},baseline:'head-A'},
      {worker:'child',number:3,status:'invalidated',names:['核对文件来源'],files:{},baseline:'head-B'}],
    handoffs:[{from:'child',to:'root',number:3,matched:false,baseline:'head-B'}],
    files:[{location:path,path:'说明 #1.txt',workers:['root','child'],sha256:sha},
      {location:null,path:'未发布成果.md',sha256:null,workers:['root']}],
    report_file:'report.md',report_sha256:sha,
  },
}
const versions=[
  {kind:'accepted',title:'v2',runId:'run-v2',parentRunId:'run-v1',versionNumber:2,snapshotSha256:sha,
   summary:'归档第二版',artifacts:[{name:'核对记录.md',path:'workspace/核对记录.md',sha256:sha,
    url:'/projects/alpha/versions/run-v2/artifacts/7'}]},
  {kind:'accepted',title:'v1',runId:'run-v1',versionNumber:1,snapshotSha256:'c'.repeat(64),
   summary:'归档初稿',report:{checks:[{name:'归档签字',status:'pass'}]},artifacts:[]},
  {commit:'d'.repeat(40),role:'delivered',title:'旧仓库候选',runId:'run-v2',artifacts:[]},
]

test('主控签发前交付页显示后端指定的独验进度',async({page})=>{
  const live={...graph,finished:false,executor_status:'running',
    nodes:graph.nodes.map(n=>({...n,status:'running'})),
    delivery:{...graph.delivery,summary:'',verdict:'',report_file:null,
      review:{template:'check',worker:'child',number:3,status:'running',verdict:null}}}
  const h=await hostFixture(page,{secure:true,api:({path})=>path==='/runs/run-beta/graph'?{json:live}:undefined})
  await h.goto(route)
  const pane=page.locator('.host-delivery:visible')
  await expect(pane.getByText('独验进行中',{exact:true})).toBeVisible()
  await expect(pane.getByText('独验通过',{exact:true})).toHaveCount(0)
})

test('只有明确已验且签名完整的快照可以成为版本起点，不按 role 或相似标识推断',()=>{
  expect(readVersions({versions}).accepted.map(item=>item.runId)).toEqual(['run-v2','run-v1'])
  expect(readVersions({versions:[]}).accepted).toEqual([])
  for(const change of [{runId:''},{snapshotSha256:'xxx'},{versionNumber:0},{commit:'other'}]) {
    expect(()=>readVersions({versions:[{...versions[0],...change}]})).toThrow()
  }
  expect(()=>readVersions({versions:[versions[0],versions[0]]})).toThrow()
})

test('并排检查按路径和摘要核对，Git 记录无摘要时保留待核对状态',()=>{
  const list=readVersions({versions}).versions
  const files=list[0].artifacts
  const compared=compareVersions([list[0],{...list[1],artifacts:[{...files[0],sha256:'d'.repeat(64)}]},
    {...list[2],artifacts:[{...files[0],sha256:undefined}]}])
  const row=compared.find(item=>item.label==='workspace/核对记录.md')
  expect(row?.changes).toEqual(['','修改','待核对'])
  expect(compareVersions([list[1],list[0]]).find(item=>item.label==='归档签字')?.changes[1]).toBe('移除')
})

test('交付证据按真实节点和轮次显示，409 保留版本错误，运行附件另走原地址',async({page})=>{
  const h=await hostFixture(page,{secure:true,api:({path})=>{
    if(path==='/runs/run-beta/graph')return {json:graph}
    if(path==='/runs/run-beta/artifacts')return {json:{artifacts:[{name:'旧稿/说明.txt',size:32}]}}
    if(path==='/runs/run-beta/delivery-files/'+encoded)return {status:409,json:{error:'文件已变化'}}
    if(path==='/runs/run-beta/artifacts/'+encodeURIComponent('旧稿')+'/'+encodeURIComponent('说明.txt'))
      return {body:'附件来自执行过程'}
  }})
  await h.goto(route)
  const pane=page.locator('.host-delivery:visible')
  await expect(pane).toContainText(summary)
  await expect(pane.locator('.fd-verdict')).toContainText('PASS')
  await expect(pane.locator('.lucide-refresh-cw')).toHaveCount(0)
  await expect(pane.locator('[data-status=invalidated]')).toContainText('第 3 轮')
  await pane.locator('[data-status=invalidated] summary').click()
  await expect(pane.locator('[data-status=invalidated]')).toContainText('核对文件来源')
  await expect(pane.locator('.fd-handoff')).toContainText('不一致')
  await expect(pane).toContainText('未发布成果.md')
  await expect(pane.getByRole('button',{name:'下载 未发布成果.md'})).toHaveCount(0)
  await expect(pane.getByRole('button',{name:'下载 report.md'})).toBeVisible()
  await button(page,'下载 说明 #1.txt').click()
  await expect(pane.getByRole('alert')).toContainText('文件版本已变化')
  const hit=h.requests.find(r=>r.path==='/runs/'+runId+'/delivery-files/'+encoded)
  expect(hit?.query.get('sha256')).toBe(sha)
  await pane.getByRole('button',{name:/运行附件/}).click()
  await button(page,'下载 说明.txt').click()
  await expect.poll(()=>h.requests.some(req=>req.path==='/runs/run-beta/artifacts/'+encodeURIComponent('旧稿')+'/'+encodeURIComponent('说明.txt'))).toBe(true)
  expect(h.requests.every(req=>req.method==='GET')).toBe(true)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain(summary)
  expect(h.unexpected).toEqual([])
})

test('项目版本按原归档索引访问，保留上版标识与快照摘要，候选提交独立呈现',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  const h=await hostFixture(page,{secure:true,api:({path})=>{
    if(path==='/projects/alpha/versions')return {json:{configured:true,versions}}
    if(path==='/projects/alpha/versions/run-v2/artifacts/7')return {body}
  }})
  await h.goto('?page=versions&project=alpha')
  const pane=page.locator('.host-delivery:visible')
  await expect(pane.locator('.fd-version')).toHaveCount(3)
  await expect(pane.locator('.fd-version').last()).toContainText('Git 提交')
  await pane.locator('[data-version="run-v2"] .fd-version-name').click()
  await expect(pane).toContainText('run-v1')
  await expect(pane).toContainText(sha)
  const next=page.waitForEvent('download')
  await button(page,'下载 核对记录.md').click()
  expect((await next).suggestedFilename()).toBe('核对记录.md')
  await button(page,'对照 V1').click()
  await button(page,'对照 V2').click()
  await pane.getByRole('button',{name:/并排对照/}).click()
  await expect(pane.locator('.fd-compare article').first()).toContainText('归档初稿')
  await expect(pane.locator('.fd-compare article').last()).toContainText('归档第二版')
  await button(page,'下一列版本').click()
  await expect(pane.locator('.fd-pager')).toContainText('2 / 2')
  await expect(pane.locator('.fd-compare article').last()).toBeInViewport()
  await button(page,'只看变化').click()
  await expect(pane.locator('.fd-compare article').last()).toContainText('新增')
  expect(await pane.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(h.requests.every(req=>req.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('交付 HTML 可从源码转到安全静态预览，保留文件和摘要，禁止外部地址和脚本',async({page})=>{
  const html='<p>审批文件</p><script>document.title="SCRIPT_SHOULD_NOT_RUN"</script><img src="https://outside.invalid/img">'
  const digest=createHash('sha256').update(html).digest('hex')
  const file={location:'workspace/check.html',path:'check.html',sha256:digest,workers:['root']}
  const h=await hostFixture(page,{secure:true,api:({path,query})=>{
    if(path==='/runs/run-beta/graph')return {json:{...graph,delivery:{...graph.delivery,files:[file]}}}
    if(path==='/runs/run-beta/delivery-files/workspace/check.html'&&query.get('sha256')===digest)
      return {headers:{'content-type':'text/html'},body:html}
  }})
  await h.goto(route)
  await button(page,'预览 check.html').click()
  await expect(page.locator('.file-plain:visible')).toContainText(html)
  await expect(page.locator('iframe')).toHaveCount(0)
  await button(page,'网页预览').click()
  const doc=page.frameLocator('iframe[title="静态网页预览"]')
  await expect(doc.locator('script,img[src]')).toHaveCount(0)
  await expect(doc.locator('p')).toHaveText('审批文件')
  await button(page,'选取元素').click()
  await doc.locator('p').hover()
  await expect(page.locator('.html-inspector-label')).toBeVisible()
  await doc.locator('p').click()
  await expect(button(page,'查看元素引用')).toContainText('审批文件')
  expect(await page.title()).not.toBe('SCRIPT_SHOULD_NOT_RUN')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('SCRIPT_SHOULD_NOT_RUN')
  expect(h.requests.every(req=>req.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('版本服务失败不会回退到演示，刷新后也不会下载其他项目的归档',async({page})=>{
  let online=false
  const sample={...versions[0],artifacts:[{name:'错配记录.txt',path:'workspace/错配记录.txt',sha256:sha,url:'/projects/beta/versions/run-v2/artifacts/2'}]}
  const h=await hostFixture(page,{secure:true,api:({path})=>path==='/projects/alpha/versions'?
    online?{json:{versions:[sample]}}:{status:503,json:{error:'版本目录暂不可用'}}:undefined})
  await h.goto('?page=versions&project=alpha')
  const pane=page.locator('.host-delivery:visible')
  await expect(pane.getByRole('alert')).toContainText('版本目录暂不可用')
  await expect(pane.locator('.fd-version')).toHaveCount(0)
  online=true
  await button(page,'重试读取版本').click()
  await pane.locator('.fd-version-name').click()
  await expect(pane).toContainText('地址或摘要不可用')
  await expect(pane.locator('.host-resource-row')).toHaveCount(0)
  expect(h.unexpected).toEqual([])
})

test('已完成 Worker 不为缺失的交付推断文件、签收或验收结论',async({page})=>{
  const h=await hostFixture(page,{api:({path})=>path==='/runs/run-beta/graph'
    ?{json:{...graph,delivery:null}}:undefined})
  await h.goto(route)
  const pane=page.locator('.host-delivery:visible')
  await expect(pane).toContainText('此轮还没有交付记录')
  await expect(pane.locator('.host-resource-row,.fd-verdict,.fd-receipt')).toHaveCount(0)
  await expect(pane).not.toContainText('验收通过')
  expect(h.unexpected).toEqual([])
})

test('交付文件预览返回后保留同一滚动位置和已展开的回执',async({page})=>{
  const files=Array.from({length:18},(_,i)=>({path:'note-'+i+'.txt',location:'workspace/note-'+i+'.txt',
    workers:['child'],sha256:sha}))
  const h=await hostFixture(page,{secure:true,api:({path})=>{
    if(path==='/runs/run-beta/graph')return {json:{...graph,delivery:{...graph.delivery,files}}}
    if(path==='/runs/run-beta/delivery-files/workspace/note-17.txt')return {body}
  }})
  await h.goto(route)
  const pane=page.locator('.host-delivery:visible')
  await pane.locator('[data-status=invalidated]>summary').click()
  const list=pane.locator('.fd-scroll')
  await button(page,'预览 note-17.txt').scrollIntoViewIfNeeded()
  const top=await list.evaluate(el=>el.scrollTop)
  expect(top).toBeGreaterThan(100)
  await button(page,'预览 note-17.txt').click()
  await expect(page.locator('.file-plain:visible')).toContainText(body)
  await button(page,'关闭文件预览').click()
  await expect(pane.locator('[data-status=invalidated]')).toHaveAttribute('open','')
  await expect.poll(()=>list.evaluate(el=>el.scrollTop)).toBe(top)
  expect(h.unexpected).toEqual([])
})

test('交付先展示失败项、真实独验状态和可用文件，路径单独检索',async({page})=>{
  const note='原始功能存在缺口，当前提交偏离验收版本。'
  const paths=Array.from({length:128},(_,i)=>({path:'.worktrees/task/very-long/worker/evidence/trace-'+i+'.json',workers:['child'],location:null}))
  const delivery={...graph.delivery,summary:note.repeat(80),verdict:'PARTIAL',review:{template:'reviewer',status:'not_started'},
    unresolved:['版本与来源不一致','功能核查（高）：语音缺少实测记录；请核对通话入口'],
    files:paths,checks:[{worker:'child',number:3,status:'failed',names:['核验生成文件'],
      items:[{name:'核验生成文件',status:'fail',exit_code:1,elapsed_ms:4109}],unresolved:['提交偏离基准']}],
  }
  const nodes=[{...graph.nodes[0],acceptanceCases:[
    {name:'保持版本',setup:'查看提交',expected:'无变化',stage:'dispatch',reportedStatus:'failed',observation:'提交已更改'},
    {name:'启动',setup:'启动',expected:'显示首屏',stage:'dispatch',reportedStatus:'passed',observation:'首屏已呈现'},
  ]},graph.nodes[1]]
  const h=await hostFixture(page,{secure:true,api:({path})=>path==='/runs/run-beta/graph'?{json:{...graph,nodes,delivery}}:undefined})
  await h.goto(route)
  const pane=page.locator('.host-delivery:visible')
  await expect(pane.getByText('独验未启动',{exact:true})).toBeVisible()
  await expect(pane.getByText('保持版本',{exact:true})).toBeVisible()
  await expect(pane.getByText('提交已更改',{exact:true})).toBeVisible()
  await expect(pane.getByText('核验生成文件',{exact:true}).first()).toBeVisible()
  await expect(pane.getByText('退出码 1',{exact:true}).first()).toBeVisible()
  await expect(pane.getByText('trace-127.json',{exact:true})).not.toBeVisible()
  await expect(button(page,'预览 report.md')).toBeVisible()
  await pane.getByRole('button',{name:/路径记录.*128/}).click()
  await pane.getByRole('searchbox',{name:'搜索交付文件'}).fill('trace-127')
  await expect(pane.getByText('trace-127.json',{exact:true})).toBeVisible()
  await expect(pane.getByRole('button',{name:/下载 trace-/})).toHaveCount(0)
  await pane.getByRole('button',{name:'展开主控原文'}).click()
  await expect(pane.locator('.fd-summary')).toContainText(note.repeat(3))
  await page.setViewportSize({width:390,height:844})
  expect(await pane.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(h.requests.every(req=>req.method==='GET')).toBe(true)
  expect(h.unexpected).toEqual([])
})

test('同一项目的会话和版本共用一次首读，自动同步期间搜索位置与会话草稿不变',async({page})=>{
  await page.clock.install()
  let calls=0
  const h=await hostFixture(page,{secure:true,api:({path})=>{
    if(path!=='/projects/alpha/versions')return
    calls++
    return {json:{configured:true,versions:calls===1?versions.slice(0,1):versions}}
  }})
  await h.goto('?page=versions&project=alpha')
  const pane=page.locator('.host-delivery:visible')
  await expect(pane.locator('.fd-version')).toHaveCount(1)
  await expect(pane.locator('.lucide-refresh-cw')).toHaveCount(0)
  expect(calls).toBe(1)
  const text=page.getByLabel('会话输入框',{exact:true})
  await text.fill('调整字体，不要抢焦点')
  const search=page.getByLabel('搜索项目版本',{exact:true})
  await search.fill('归档')
  await page.clock.fastForward(20500)
  await expect(pane.locator('.fd-version')).toHaveCount(2)
  expect(calls).toBe(2)
  await expect(search).toHaveValue('归档')
  await expect(search).toBeFocused()
  await expect(text).toHaveValue('调整字体，不要抢焦点')
  expect(h.unexpected).toEqual([])
})
