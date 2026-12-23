import {expect,test} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

test('Worker 终端按服务端状态切换控制权，人工命令只发一次并绑定实际代次',async({page})=>{
  let workspace:unknown
  const actions:Record<string,unknown>[]=[]
  const identity={id:'attached',run:'run-beta',worker:'n003-work',delivery:2,name:'n003 · 检查页面'}
  const h=await hostFixture(page,{api:({path,method,body})=>{
    if(path==='/workspace')return {json:workspace}
    if(path==='/projects/beta/workspace/console'&&method==='POST'){
      actions.push(body)
      return {json:{...identity,control:'operator'}}
    }
  }})
  const state=h.workspace()
  workspace={...state,capabilities:{projectWorkspace:true},projects:state.projects.map(p=>
    p.id==='beta'?{...p,workerTerminals:[{...identity,control:'worker'}]}:p)}
  await page.addInitScript(()=>{
    class LiveStream {
      onmessage?:(event:MessageEvent)=>void
      url:string
      constructor(url:string){this.url=url;(window as any).stream=this}
      close(){if((window as any).stream===this)delete (window as any).stream}
    }
    Object.defineProperty(window,'EventSource',{value:LiveStream})
  })
  async function push(control:string,generation:number,state='done'){
    const channels=[
      {id:'me',name:'PowerShell 1',state:'ready',cwd:'D:\\Fixture\\beta',generation:0,background:false,children:[]},
      {...identity,control,state,generation,pid:3224,cwd:'D:\\Fixture\\beta\\.worktrees\\sample',children:[],
        background:false,canTakeOver:control==='worker',canInterrupt:state==='running'},
    ]
    await page.evaluate(value=>(window as any).stream.onmessage({data:JSON.stringify(value)}),
      {channels,selected:'attached',lines:[{kind:'stdout',seq:1,text:'Worker output'}],history:[],firstSeq:1})
  }
  await h.goto('?project=beta&session=session-c')
  const click=(name:string)=>page.getByRole('button',{name,exact:true}).click()
  await click('山谷项目 · 1 个 Worker 终端')
  await page.waitForFunction(()=>String((window as any).stream?.url).includes('selected=attached'))
  const input=page.getByLabel('PowerShell 输入')
  await push('worker',1,'running')
  await expect(input).toHaveCount(0)
  await click('暂停并接管')
  await expect.poll(()=>actions.length).toBe(1)
  await expect(input).toHaveCount(0)
  await push('requested',2,'running')
  await expect(page.getByText('等待交接',{exact:true})).toBeVisible()
  await expect(input).toHaveCount(0)
  await push('operator',3)
  await input.fill("Write-Host '仅本地输入'")
  await input.press('Enter')
  await expect.poll(()=>actions.length).toBe(2)
  await push('operator',4,'running')
  await expect(page.getByRole('button',{name:'交还并继续'})).toBeDisabled()
  await push('operator',4)
  await click('交还并继续')
  await expect.poll(()=>actions.length).toBe(3)
  await push('worker',5)
  await expect(input).toHaveCount(0)
  await push('finished',6)
  await expect(page.getByRole('button',{name:'暂停并接管'})).toHaveCount(0)
  await expect(page.getByLabel('终端输出')).toContainText('Worker output')
  expect(actions).toEqual([{action:'takeOver',id:'attached',generation:1},
    {action:'run',id:'attached',generation:3,command:"Write-Host '仅本地输入'"},
    {action:'release',id:'attached',generation:4}])
  const retained=await page.evaluate(()=>[localStorage,sessionStorage].map(s=>JSON.stringify(s)).join(' '))
  expect(retained).not.toContain('仅本地输入')
  expect(h.unexpected).toEqual([])
})
