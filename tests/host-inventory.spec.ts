import {expect,test} from 'playwright/test'
import {bindFolder,chooseFolder,createProject,createSession,inventory,loadInventory,loadSources,openFolder} from '../src/forchat/inventory'

const source={sessionId:'s-user',messageId:'m-1'}
const run={id:'r1',title:'改版',task:'验收记录待复核',status:'pending',taskSource:source,
  sessionId:'s-archive',workflowId:'heavy',order:48,canRetry:false,retryOf:'r0'}
const project={id:'p1',name:'项目甲',sessions:[
  {id:'s-user',title:'原需求',workflowId:'requirement-driven',runIds:[],archived:false},
  {id:'s-archive',title:'归档会话',workflowId:'heavy',runIds:['r0','r1'],archived:true},
],runs:[run,{id:'r0',status:'rejected',workflowId:null,sessionId:'s-archive',startedAt:20}],
maintenance:{sourceBound:true,acceptedRunId:'accepted-old',activeRunId:'r1'}}
const workspace={dot:{id:'dot'},batches:[{id:'batch'}],projects:[project,
  {id:'p2',name:'项目乙',sessions:[],runs:[{id:'r1',task:'批次运行',status:'queued',sessionId:null}]}]}
const registry={projects:[{id:'p1',name:'项目甲',created_at:10},{id:'fresh',name:'刚创建',archived:true}]}
const templates={templates:[
  {id:'requirement-driven',name:'需求驱动',enabled:true,nodes:[{name:'主控'}]},
  {id:'heavy',name:'重型开发',enabled:false},{id:'unknown',name:'状态未知'},
]}

test('项目按真实 ID 合并，不从当前会话推断历史工作流，不混用归档与请求来源',()=>{
  const result=inventory(workspace,registry,templates)
  expect(result.projects.map(p=>p.id)).toEqual(['p1','p2','fresh'])
  const [p1,p2,fresh]=result.projects
  expect(result.raw).toBe(workspace)
  expect(p1.raw.created_at).toBe(10)
  expect(p1).toMatchObject({sourceBound:true,activeRunId:'r1',acceptedRunId:'accepted-old'})
  expect(p1.sessions[0]).toMatchObject({id:'s-user',workflowId:'requirement-driven',runIds:[]})
  expect(p1.sessions[1]).toMatchObject({archived:true,runIds:['r0','r1']})
  expect(p1.runs[0]).toMatchObject({projectId:'p1',id:'r1',workflowId:'heavy',task:run.task,
    sourceSessionId:'s-user',sourceMessageId:'m-1',sessionId:'s-archive',status:'pending'})
  expect(p1.runs[0].raw).toBe(run)
  expect(p1.runs[1]).toMatchObject({workflowId:null,status:'rejected',order:20})
  expect(p1.runs[1].sourceSessionId).toBeUndefined()
  expect(p2.runs[0]).toMatchObject({projectId:'p2',id:'r1',status:'queued'})
  expect(p2.runs[0].sessionId).toBeUndefined()
  expect(fresh).toMatchObject({archived:true,sessions:[],runs:[],sourceBound:false})
  expect(result.workflows.map(w=>w.enabled)).toEqual([true,false,false])
  expect(result.workflows[0].raw).toBe(templates.templates[0])
})

test('拒绝损坏的列表、重复标识与归属不一致的会话或运行',()=>{
  expect(()=>inventory({},registry,templates)).toThrow('/workspace')
  expect(()=>inventory(workspace,{},templates)).toThrow('/projects')
  expect(()=>inventory(workspace,registry,{})).toThrow('/workflow-templates')
  expect(()=>inventory({projects:[project,project]},registry,templates)).toThrow('重复')
  expect(()=>inventory({projects:[{...project,runs:[{...run,project_id:'another'}]}]},registry,templates)).toThrow('运行所属项目')
  expect(()=>inventory({projects:[{...project,sessions:[{id:'s',projectId:'p2'}]}]},registry,templates)).toThrow('会话所属项目')
})

// Test the real request wrappers with a process-local fake, never a live host.
async function intercept(routes:Record<string,unknown>,exercise:(sent:unknown[])=>Promise<void>) {
  const original=globalThis.fetch
  const location=Object.getOwnPropertyDescriptor(globalThis,'location')
  const origin='https://inventory.invalid'
  const sent:unknown[]=[]
  Object.defineProperty(globalThis,'location',{configurable:true,value:{origin}})
  globalThis.fetch=async (target,init)=>{
    const url=new URL(String(target))
    if(url.origin!==origin||init?.redirect!=='error'||init.mode!=='same-origin')throw Error('unexpected transport')
    init.signal?.throwIfAborted()
    const body=init.body&&JSON.parse(String(init.body))
    sent.push([init.method??'GET',url.pathname,body])
    const route=await routes[url.pathname]
    return route instanceof Response?route:Response.json(route??{error:'unknown'},{status:route?200:404})
  }
  try {await exercise(sent)} finally {
    globalThis.fetch=original
    if(location)Object.defineProperty(globalThis,'location',location)
    else Reflect.deleteProperty(globalThis,'location')
  }
}

test('读取三个真实接口，接口拒绝时不回退演示；支持取消过期请求',async()=>{
  const routes={'/projects':registry,'/workspace':workspace,'/workflow-templates':templates}
  await intercept(routes,async sent=>{
    expect((await loadInventory()).projects).toHaveLength(3)
    expect(sent).toEqual([['GET','/workspace',undefined],['GET','/projects',undefined],['GET','/workflow-templates',undefined]])
    const abort=new AbortController()
    abort.abort()
    await expect(loadInventory(abort.signal)).rejects.toMatchObject({name:'AbortError'})
    expect(sent).toHaveLength(3)
  })
  await intercept({...routes,'/workspace':Response.json({error:'暂不可用'},{status:503})},async()=>{
    await expect(loadInventory()).rejects.toMatchObject({status:503,message:'暂不可用'})
  })
})

test('创建项目必须绑定目录，绑定既有项目、自动与显式工作流会话分别提交',async()=>{
  const folder='D:/Fixture/新项目'
  const target={id:'p1',name:'新项目'}
  await intercept({'/projects':target,'/projects/p1/source':{source:folder},'/sessions':{id:'s-created',project_id:'p1'}},async sent=>{
    await expect(createProject(target.name,'','empty')).rejects.toThrow('目录')
    await expect(createProject('字'.repeat(51),folder,'existing')).rejects.toThrow('50')
    expect(sent).toHaveLength(0)
    expect(await createProject(' 新项目 ',folder,'empty')).toBe(target.id)
    await bindFolder(target.id,folder)
    expect(await createSession(target)).toBe('s-created')
    expect(await createSession(target,'requirement-driven')).toBe('s-created')
    const session={project_id:target.id,project_name:target.name,title:'新会话'}
    expect(sent).toEqual([
      ['POST','/projects',{name:'新项目',source:folder,mode:'empty'}],
      ['POST','/projects/p1/source',{source:folder}],
      ['POST','/sessions',session],
      ['POST','/sessions',{...session,workflow_id:'requirement-driven'}],
    ])
  })
  await intercept({'/sessions':{id:'s-foreign',project_id:'p2'}},async()=>{
    await expect(createSession(target)).rejects.toThrow('所属项目不匹配')
  })
})

test('目录选择取消不产生绑定，打开目录仅传项目 ID，嵌入页没有权限',async()=>{
  const original=Object.getOwnPropertyDescriptor(globalThis,'window')
  const opened:string[]=[]
  const host={isElectron:true,chooseProjectFolder:async()=>null,openProjectFolder:async(id:string)=>{opened.push(id)}}
  const shell={top:null as unknown,forchat:host}
  Object.defineProperty(globalThis,'window',{configurable:true,value:shell})
  try{
    await expect(openFolder('p1')).rejects.toThrow('桌面主窗口')
    expect(opened).toHaveLength(0)
    shell.top=shell
    expect(await chooseFolder()).toBeNull()
    await openFolder('p1')
    expect(opened).toEqual(['p1'])
    host.isElectron=false
    await expect(chooseFolder()).rejects.toThrow('桌面主窗口')
  }finally{
    if(original)Object.defineProperty(globalThis,'window',original)
    else Reflect.deleteProperty(globalThis,'window')
  }
})

test('只按服务端 archiveOnly 折叠会话，渲染目录不请求任何会话正文',async()=>{
  const archive={id:'s-archive',title:'随便一个标题',runIds:['r1'],updatedAt:100,archiveOnly:true}
  const original={id:'s-user',title:'项目持续更新',runIds:[]}
  const input={projects:[{...project,runs:[run],sessions:[archive,original]}]}
  await intercept({'/workspace':input,'/projects':registry,'/workflow-templates':templates},async sent=>{
    const item=(await loadInventory()).projects[0]
    expect(item.sessions[0].archiveOnly).toBe(true)
    expect(item.sessions[1].archiveOnly).toBeUndefined()
    expect(item.sessions[0].raw).toEqual(archive)
    expect(item.runs[0]).toMatchObject({sessionId:archive.id,sourceSessionId:original.id})
    archive.archiveOnly=false
    expect((await loadInventory()).projects[0].sessions[0].archiveOnly).toBeUndefined()
    expect(sent).toHaveLength(6)
    expect(sent.some(([,path])=>path.includes('/messages'))).toBe(false)
  })
})

test('缺少服务端归档标记时保留会话，名称和运行来源不能代替服务端判断',()=>{
  const journal={id:'s-archive',title:'项目持续更新',runIds:['r1'],updatedAt:205}
  for(const taskSource of [undefined,{}, {sessionId:'s-user'},run.taskSource]) {
    const data=inventory({projects:[{...project,runs:[{...run,taskSource}],sessions:[journal,project.sessions[0]]}]},registry,templates)
    expect(data.projects[0].sessions[0].archiveOnly).toBeUndefined()
  }
})

test('项目源失败也等待模板请求结束，避免下一次自动读取和未完成请求重叠',async()=>{
  let finish!:(value:unknown)=>void
  const slow=new Promise(resolve=>{finish=resolve})
  await intercept({'/projects':Response.json({error:'目录不可用'},{status:503}),'/workflow-templates':slow},async()=>{
    let finished=false
    const attempt=loadSources().catch(error=>error).finally(()=>{finished=true})
    await new Promise(resolve=>setImmediate(resolve))
    expect(finished).toBe(false)
    finish(templates)
    expect(await attempt).toMatchObject({status:503,message:'目录不可用'})
  })
})
