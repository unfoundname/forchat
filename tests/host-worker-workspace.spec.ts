import {expect,test} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

const trees=['alpha','beta'].map((key,index)=>({
  id:key,run:'run-beta',worker:'w'+(index+1),delivery:1,kind:'worktree',current:true,
  name:'w'+(index+1)+' · '+key,control:index?'worker':'operator',canWrite:index===0,canTakeOver:index===1,
  lastFile:'index.html',directory:key,generation:8+index,terminal:key,
}))

test('同名文件的未保存编辑跟随工作树，切换终端和进程不会交还控制权或保存到兄弟分支',async({page})=>{
  let workspace:unknown
  const writes:{path:string;body:any}[]=[]
  const docs:Record<string,string>={alpha:'alpha-v1',beta:'beta-v1'}
  const h=await hostFixture(page,{api:({path,method,body,query})=>{
    if(path==='/workspace')return {json:workspace}
    const tree=trees.find(w=>path==='/projects/beta/workspace/'+w.id+'/document')
    if(tree){
      if(method==='POST'){
        writes.push({path,body})
        docs[tree.id]=body.text
      }
      const revision=tree.id+'-'+writes.length
      return {json:{path:'index.html',revision,...query.get('revision')===revision?{unchanged:true}:{text:docs[tree.id]}}}
    }
  }})
  const state=h.workspace()
  workspace={...state,capabilities:{projectWorkspace:true,workerSpaces:true},projects:state.projects.map(p=>
    p.id==='beta'?{...p,workerSpaces:trees}:p)}
  await page.addInitScript(rows=>{
    class Stream {
      onmessage?:(v:MessageEvent)=>void
      constructor(url:string){
        const name=new URL(url).pathname.split('/').at(-2)
        const row=rows.find(r=>r.id===name)
        if(!row)return
        const data=JSON.stringify({channels:[{...row,state:'done',command:row.id,cwd:row.id,pid:10,background:false,children:[]}],
          selected:name,lines:[{kind:'stdout',seq:1,text:name+' console'}],firstSeq:1,history:[]})
        queueMicrotask(()=>this.onmessage?.(new MessageEvent('message',{data})))
      }
      close(){}
    }
    Object.defineProperty(window,'EventSource',{value:Stream})
  },trees)
  await h.goto('?project=beta&session=session-c&run=run-beta&worker=w1&page=editor')
  const click=(name:string)=>page.getByRole('button',{name,exact:true}).click()
  const choose=async(k:number)=>{
    await expect(page.locator('.sidebar')).not.toContainText(trees[k].name)
    await click('切换工作区')
    await page.getByRole('menuitemradio').filter({hasText:trees[k].name}).click()
  }
  const editor=page.getByLabel('编辑 index.html')
  const save=page.getByRole('button',{name:'保存文件'})
  await expect(editor).toContainText('alpha-v1')
  await editor.click()
  await editor.press('Control+End')
  await page.keyboard.type(' unsaved')
  await expect(save).toBeEnabled()
  await choose(1)
  await expect(editor).toContainText('beta-v1')
  await expect(editor).not.toContainText('unsaved')
  await expect(save).toBeDisabled()
  await click('切到终端')
  await expect(page.getByLabel('终端输出')).toContainText('beta console')
  await choose(0)
  await expect(page.getByLabel('终端输出')).toContainText('alpha console')
  await expect(page.getByRole('button',{name:'交还并继续'})).toBeDisabled()
  await click('切到后台进程')
  await expect(page.getByLabel('终端输出')).toContainText('alpha console')
  await choose(1)
  await expect(page.getByLabel('终端输出')).toContainText('beta console')
  await choose(0)
  await click('切到代码编辑器')
  await expect(editor).toContainText('alpha-v1 unsaved')
  expect(writes).toEqual([])
  await save.click()
  await expect(save).toBeDisabled()
  expect(writes).toEqual([{path:'/projects/beta/workspace/alpha/document',
    body:{action:'save',path:'index.html',generation:8,revision:'alpha-0',text:'alpha-v1 unsaved'}}])
  expect(docs.beta).toBe('beta-v1')
  await click('切到终端')
  await expect(page.getByRole('button',{name:'交还并继续'})).toBeEnabled()
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('alpha-v1')
  expect(h.unexpected).toEqual([])
})

test('从拓扑选中实例，保留图和详情并将下一次文件读取绑定到该实例',async({page})=>{
  const tree=trees[0]
  const h=await hostFixture(page,{api:({path,query})=>{
    if(path==='/workspace'){
      const state=h.workspace()
      return {json:{...state,capabilities:{projectWorkspace:true,workerSpaces:true},
        projects:state.projects.map(p=>p.id==='beta'?{...p,workerSpaces:[tree]}:p)}}
    }
    if(path==='/runs/run-beta/workers/w1/history')return {json:{events:[]}}
    if(path==='/projects/beta/workspace/alpha/document')
      return {json:{path:query.get('path'),revision:'alpha-1',text:'graph selection'}}
  }})
  await h.goto('?project=beta&session=session-c&run=run-beta&page=graph')
  const graph=page.locator('.live-graph:visible')
  await graph.locator('[data-instance="w1"]').first().click()
  await expect(graph.locator('.live-details')).toBeVisible()
  await expect(page.getByRole('button',{name:'切换工作区',exact:true})).toContainText(tree.name)
  await page.getByRole('button',{name:'切到代码编辑器'}).click()
  await expect(page.getByLabel('编辑 index.html')).toContainText('graph selection')
  expect(h.unexpected).toEqual([])
})

test('恢复的工作树只读，终端只显示自己的轮次，不能从头执行旧命令',async({page})=>{
  let restored=false
  const tree={...trees[0],delivery:2,control:'finished',archived:true,terminal:null,canWrite:false}
  const h=await hostFixture(page,{api:({path,method,query})=>{
    if(path==='/workspace'){
      const state=h.workspace()
      return {json:{...state,capabilities:{projectWorkspace:true,workerSpaces:true},
        projects:state.projects.map(p=>p.id==='beta'?{...p,runs:p.runs.map(r=>({...r,status:'done'})),
          workerSpaces:restored?[tree]:[]}:p)}}
    }
    if(path==='/projects/beta/workspace/spaces'&&method==='GET'&&query.get('runId')==='run-beta'){
      restored=true
      return {json:{restored}}
    }
    if(path==='/runs/run-beta/workers/w1/history')return {json:{events:[
      {tool:'bash',delivery:1,result:'other-round'},{tool:'read',delivery:2,result:'unrelated'},
      {tool:'bash',delivery:2,result:'worker archived output'}]}}
  }})
  await h.goto('?project=beta&session=session-c&run=run-beta&worker=w1&page=terminal')
  const console=page.getByLabel('终端输出')
  await expect(console).toContainText('worker archived output')
  await expect(console).not.toContainText(/other-round|unrelated/)
  await expect(page.getByLabel('PowerShell 输入')).toHaveCount(0)
  expect(h.requests.filter(r=>r.path.includes('/workspace/')&&r.method!=='GET')).toHaveLength(0)
  expect(h.unexpected).toEqual([])
})
