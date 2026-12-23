import {createHash} from 'node:crypto'
import {expect,test,type Page} from 'playwright/test'
import {hostFixture,type MockRequest} from './helpers/hostFixture'

const route='?project=alpha&session=session-a'
const chat=(page:Page)=>page.getByRole('log',{name:'会话消息'})
const source='D:\\Fixture\\星港项目'
const entry={name:'设计 简要.md',kind:'file',size:20,modified:8}

function repository({method,path,query}:MockRequest) {
  if(method!=='GET')return
  if(path==='/projects/alpha/source')return {json:{source}}
  if(path==='/projects/alpha/repository') {
    const folder=query.get('path')
    if(!folder)return {json:{entries:[{name:'docs',kind:'directory'},{...entry,name:'README.md'}]}}
    if(folder==='docs')return {json:{entries:[entry]}}
  }
  if(path==='/projects/alpha/repository-file'&&['docs/设计 简要.md','README.md'].includes(query.get('path')??''))
    return {body:'当前项目的已核对内容',headers:{'content-type':'text/plain;charset=UTF-8'}}
}

test('两方消息按 Markdown 阅读，段落、表格和代码互不干扰，原代码可复制',async({page})=>{
  await page.addInitScript(()=>{
    let content=''
    Object.defineProperty(navigator,'clipboard',{value:{
      writeText:async(text:string)=>{content=text},readText:async()=>content,
    }})
  })
  const h=await hostFixture(page)
  const q=h.sessions[0].messages
  q[0].text='请看 **这一版** 和 `README.md`。'
  const code='const file = "README.md";\nconsole.log(file)'
  q[1].text=[
    '## 自检结果','','> 内容仅供核对','','- **布局**清晰','- [ ] 需要复核','',
    '|项目|方式|','|---|---|','|入口|[说明](./README.md)|','',
    '```ts',code,'```','','[网页](https://example.org/guide) · 结束',
  ].join('\n')
  await h.goto(route)
  const list=chat(page)
  await expect(list.locator('.user-says strong')).toHaveText('这一版')
  await expect(list.getByRole('heading',{name:'自检结果'})).toBeVisible()
  await expect(list.locator('blockquote')).toContainText('内容仅供核对')
  await expect(list.getByRole('checkbox')).toBeDisabled()
  await expect(list.locator('table tbody tr')).toHaveCount(1)
  await expect(list.getByRole('link',{name:'网页'})).toHaveAttribute('href','https://example.org/guide')
  await expect(list.locator('pre a,pre button')).toHaveCount(0)
  await expect(list.locator('pre code')).toHaveText(code)
  await list.getByRole('button',{name:'复制代码'}).click()
  await expect.poll(()=>page.evaluate(()=>navigator.clipboard.readText())).toBe(code)
  await expect(list.getByRole('link',{name:'README.md'})).toHaveCount(1)
  await expect(list.getByRole('link',{name:'说明'})).toHaveCount(1)
  expect(h.unexpected).toEqual([])
})

test('文件行号与行列范围在一个预览页内定位，重复打开不会读错文件或读取两次',async({page})=>{
  const text=Array.from({length:120},(_,i)=>'source row '+(i+1)).join('\r\n')
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path==='/projects/alpha/repository-file')return {body:text,headers:{'content-type':'text/plain'}}
    return repository(ctx)
  }})
  h.sessions[0].messages[1].text='[两行](README.md#L81-L82)，再看 `README.md:8:8`，以及 [超出范围](README.md#L222)。'
  await h.goto(route)
  const list=chat(page)
  const marked=()=>page.evaluate(()=>Array.from(CSS.highlights.get('file-source')??[],r=>r.toString()).join())
  await list.getByRole('link',{name:'两行'}).click()
  await expect.poll(marked).toBe('source row 81\r\nsource row 82')
  await expect.poll(()=>page.locator('.file-plain:visible').evaluate(el=>el.scrollTop)).toBeGreaterThan(200)
  await list.getByRole('link',{name:'README.md:8:8'}).click()
  await expect.poll(marked).toBe('row 8')
  await expect(page.getByRole('tab',{name:/README.md/})).toHaveCount(1)
  await list.getByRole('link',{name:'超出范围'}).click()
  await expect(page.getByText('文件预览中没有这个行号或列号。')).toBeVisible()
  await expect.poll(marked).toBe('')
  expect(h.requests.filter(r=>r.path.endsWith('/repository-file'))).toHaveLength(1)
  expect(h.unexpected).toEqual([])
})

test('在长回复中间点文件，展开再收起预览后仍能接着读',async({page})=>{
  const h=await hostFixture(page,{api:repository})
  const row='同一条消息里长段落占据多行，打开文件前后的换行位置会有变化。'.repeat(5)
  h.sessions[0].messages[1].text=Array.from({length:36},(_,i)=>i===18?'阅读 README.md。':row).join('\n\n')
  await h.goto(route)
  const link=chat(page).getByRole('link',{name:'README.md'})
  await link.evaluate(el=>el.scrollIntoView({block:'center'}))
  await link.click()
  await expect(page.getByText('当前项目的已核对内容',{exact:true})).toBeVisible()
  await expect(link).toBeInViewport()
  await page.getByRole('button',{name:'收起预览区',exact:true}).click()
  await expect(link).toBeInViewport()
  expect(h.unexpected).toEqual([])
})

test('相对、绝对、带空格及中文的链接在右边共用项目文件浏览器，目录能再次定位',async({page})=>{
  const h=await hostFixture(page,{api:repository})
  h.sessions[0].messages[1].text=[
    '请看 README.md，或 [设计](./docs/设计%20简要.md#L1)。',
    '`D:\\Fixture\\星港项目\\docs\\设计 简要.md:1` 和 docs/。',
    '原始地址 D:\\Fixture\\星港项目\\docs\\设计 简要.md。',
  ].join('\n')
  await h.goto(route)
  const log=chat(page)
  await expect(log.getByRole('link')).toHaveCount(5)
  expect(h.requests.some(r=>r.path.includes('repository'))).toBe(false)
  await log.getByRole('link',{name:'设计',exact:true}).click()
  await expect(page.getByText('当前项目的已核对内容',{exact:true})).toBeVisible()
  await log.getByRole('link',{name:source+'\\docs\\设计 简要.md',exact:true}).click()
  await expect.poll(()=>h.requests.some(r=>r.path==='/projects/alpha/source')).toBe(true)
  await expect(page.getByRole('tab',{name:/设计 简要.md/})).toHaveCount(1)
  const dir=log.getByRole('link',{name:'docs/'})
  await dir.click()
  const folder=page.getByRole('region',{name:'项目文件'})
  await expect(folder.getByRole('button',{name:entry.name})).toBeVisible()
  await folder.getByRole('button',{name:'星港项目'}).click()
  await expect(folder.getByRole('button',{name:'README.md'})).toBeVisible()
  await dir.click()
  await expect(folder.getByRole('button',{name:entry.name})).toBeVisible()
  await log.getByRole('link',{name:'README.md'}).press('Enter')
  await expect.poll(()=>h.requests.filter(r=>r.path.endsWith('/repository-file')).map(r=>r.query.get('path')))
    .toEqual(['docs/设计 简要.md','README.md'])
  expect(h.unexpected).toEqual([])
})

test('代码和不可信地址不打开，跨项目路径不传给文件接口，不自动加载网络图片',async({page})=>{
  const h=await hostFixture(page,{api:repository})
  h.sessions[0].messages[1].text=[
    '[脚本](javascript:alert%281%29) [跨域](//example.org/1) [上级](../x.md) [编码](%2e%2e%2fx.md)',
    '[帐密](https://user:pass@example.org/img) [本地](file://server/share/a.md) [协议](data:text/html,hello)',
    '![远程图片](https://example.org/a.png) [外部文件](D:/Fixture/星港项目2/secrets.txt)',
    '`npm run build` 和 Node.js，../abc.md 以及 `.git/config`。',
    '<img src=x onerror=alert(1)>',
  ].join('\n')
  await h.goto(route)
  const list=chat(page)
  await expect(list.getByRole('link')).toHaveCount(2)
  await expect(list.locator('img,iframe,script')).toHaveCount(0)
  await list.getByRole('link',{name:'外部文件'}).click()
  await expect(page.getByText(/路径在当前项目目录之外/)).toBeVisible()
  expect(h.requests.some(r=>r.path.includes('repository'))).toBe(false)
  expect(h.unexpected).toEqual([])
})

test('下发要求和验收条件独立展开，无三角标、重复序号或虚假通过状态，翻阅文件后留在原条目',async({page})=>{
  const criteria=Array.from({length:11},(_,i)=>(i+1)+'. '+(i===5?'阅读 README.md。':'核对 **界面** 及窄屏布局，保留可查证的材料。')).join('\n')
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path==='/workspace')return {json:{...h.workspace(),capabilities:{savedWork:true}}}
    if(ctx.path==='/sessions/session-a/messages')return {json:{
      messages:[{id:'m1',role:'user',text:'从空目录开始。'}],
      work:[{id:'work-01',revision:1,status:'started',runId:'run-original',
        title:'首页调整',requirements:'## 执行范围\n\n**保持**布局。',acceptance:criteria,
        base:{baseMode:'working-directory'},workflow:{id:'requirement-driven'},
        source:{sessionId:'session-a',messageId:'m1',attachmentIds:[]}}],
    }}
    return repository(ctx)
  }})
  await h.goto(route)
  const brief=chat(page).getByRole('region',{name:'已下发需求'})
  const conditions=brief.getByRole('button',{name:/验收条件.*11/})
  await expect(conditions).toHaveAttribute('aria-expanded','false')
  await expect(brief.locator('summary,details,.lucide-chevron-right,.lucide-chevron-down')).toHaveCount(0)
  await brief.getByRole('button',{name:'查看下发要求'}).press('Space')
  await expect(brief.getByRole('heading',{name:'执行范围'})).toBeVisible()
  await conditions.press('Enter')
  await expect(brief.getByRole('heading',{name:'执行范围'})).toHaveCount(0)
  const rows=brief.locator('ol>li')
  await expect(rows).toHaveCount(11)
  await expect(rows.first().locator('p')).toHaveText('核对 界面 及窄屏布局，保留可查证的材料。')
  await expect(brief.getByRole('checkbox')).toHaveCount(0)
  await rows.nth(5).getByRole('link').click()
  await expect(page.getByText('当前项目的已核对内容',{exact:true})).toBeVisible()
  await expect(conditions).toHaveAttribute('aria-expanded','true')
  await expect(rows.nth(5)).toBeInViewport()
  await page.setViewportSize({width:390,height:830})
  await conditions.click()
  await conditions.click()
  await expect(rows).toHaveCount(11)
  await expect.poll(()=>chat(page).evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  await expect(rows.first()).toBeInViewport()
  expect(h.unexpected).toEqual([])
})

test('历史需求命中本轮交付时，按原始位置与摘要预览，不能换成当前工作区同名文件',async({page})=>{
  const body='这份文档属于原始交付'
  const sha=createHash('sha256').update(body).digest('hex')
  const h=await hostFixture(page,{api:ctx=>{
    if(ctx.path==='/runs/run-historic/graph')return {json:{
      run_id:'run-historic',nodes:[],timeline:[],finished:true,
      delivery:{files:[{path:'README.md',location:'workspace/README.md',sha256:sha}]},
    }}
    if(ctx.path==='/runs/run-historic/delivery-files/workspace/README.md'&&ctx.query.get('sha256')===sha)
      return {body,headers:{'content-type':'text/plain;charset=UTF-8'}}
  }})
  const session=h.sessions[0]
  session.messages[0].text='请交付 README.md。'
  session.runIds.push('run-historic')
  h.runs.push({id:'run-historic',title:'历史交付',task:'一起交付',status:'done',sessionId:session.id,
    workflowId:'requirement-driven',startedAt:1797150015,order:1797150015,canRetry:false,
    taskSource:{sessionId:session.id,messageId:session.messages[0].id}})
  await h.goto(route)
  await chat(page).getByRole('link',{name:'README.md'}).click()
  await expect(page.getByText(body,{exact:true})).toBeVisible()
  expect(h.requests.some(r=>r.path.includes('repository'))).toBe(false)
  expect(h.unexpected).toEqual([])
})
