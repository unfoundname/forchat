import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { Page } from 'playwright/test'

export type MockRequest={method:string;path:string;query:URLSearchParams;body:any;headers:Record<string,string>}
export type MockResponse={status?:number;json?:unknown;body?:string|Buffer;headers?:Record<string,string>}
export type HostOptions={
  electron?:boolean
  folder?:string|null
  secure?:boolean
  api?:(ctx:MockRequest)=>MockResponse|undefined|Promise<MockResponse|undefined>
}
type Message={id:string;role:string;text:string;created_at:number;attachments?:Array<Record<string,string>>}
type Session={id:string;title:string;projectId:string;workflowId:string|null;messages:Message[];runIds:string[];journal?:boolean}
type RunRecord={id:string;title:string;task:string;status:string;sessionId:string;workflowId:string;
  order:number;startedAt:number;canRetry:boolean;taskSource?:{sessionId:string;messageId:string}}

export const hostOrigin='https://workbench.test'
const at=1797150000
const workflowId='requirement-driven'
const templates=[
  {id:workflowId,name:'需求驱动',enabled:true},
  {id:'project-maintenance',name:'项目持续更新',enabled:true},
  {id:'retired',name:'已停用模板',enabled:false},
].map(item=>({...item,entry:'root',version:1,builtin:true,draft:false,limits:{},parts:{},sharedTools:[],
  nodes:['root','developer'].map(name=>({name,role:name,roleFile:null,use:null,
    description:name==='root'?'统筹开发':'实现需求',canSpawn:['developer'],tools:[],skills:[],budget:{},
    contextTokens:16000,maxWorkers:null,requiresCheckReceipt:false})),
  edges:[{from:'root',to:'developer'},{from:'developer',to:'developer'}]}))

const response=(json:unknown,status=200):MockResponse=>({status,json})
const invalid=(error:string,status=400)=>response({error},status)
const keys=(input:any,required:string[],optional:string[]=[])=>!!input&&typeof input==='object'&&!Array.isArray(input)
  &&required.every(k=>Object.hasOwn(input,k))&&Object.keys(input).every(k=>required.includes(k)||optional.includes(k))

function service() {
  const projects=[{id:'alpha',name:'星港项目',created_at:at},{id:'beta',name:'山谷项目',created_at:at+1}]
  const folders=new Map([['alpha','D:\\Fixture\\alpha'],['beta','D:\\Fixture\\beta']])
  const sessions:Session[]=[
    {id:'session-a',title:'首页调整',projectId:'alpha',workflowId,runIds:[],messages:[
      {id:'m-000000000001',role:'user',text:'星港首页的标题要清楚。',created_at:at+2},
      {id:'m-000000000002',role:'assistant',text:'已收到星港首页的要求。',created_at:at+3},
    ]},
    {id:'session-b',title:'通知修订',projectId:'alpha',workflowId,runIds:[],messages:[
      {id:'m-000000000003',role:'user',text:'星港通知只展示一次。',created_at:at+1},
    ]},
    {id:'session-c',title:'文档归档',projectId:'beta',workflowId,runIds:['run-beta'],messages:[
      {id:'m-000000000004',role:'user',text:'请归档山谷文档。',created_at:at},
    ]},
  ]
  const runs:RunRecord[]=[{id:'run-beta',title:'整理山谷资料',task:'正在归档山谷资料',sessionId:'session-c',
    workflowId,status:'running',canRetry:false,order:at+4,startedAt:at+4}]
  const starts=new Map<string,MockResponse>()
  const media=new Map<string,MockResponse>()
  let sessionSeq=0,messageSeq=4,fileSeq=0
  const summary=(s:Session)=>({id:s.id,title:s.title,runIds:s.runIds,workflowId:s.workflowId,archived:false,
    ...(s.journal&&!s.messages.length?{archiveOnly:true}:{}),
    accessMode:'workspace',createdAt:at,updatedAt:s.messages.at(-1)?.created_at??at})
  const sessionRecord=(s:Session)=>({id:s.id,title:s.title,project_id:s.projectId,access_mode:'workspace',
    project_name:projects.find(p=>p.id===s.projectId)?.name,workflow_id:s.workflowId,created_at:at,
    updated_at:s.messages.at(-1)?.created_at??at,messages:s.messages,run_ids:s.runIds,briefs:[],status:'discussing'})
  function workspace() {
    return {projects:projects.map(p=>{
      const group=sessions.filter(s=>s.projectId===p.id)
      const linked=runs.filter(r=>group.some(s=>s.id===r.sessionId))
      return {id:p.id,name:p.name,sessions:group.map(summary),runs:linked,createdAt:p.created_at,archived:false,pinned:false,
        maintenance:{sourceBound:folders.has(p.id),acceptedRunId:null,
          activeRunId:linked.find(r=>r.status==='running')?.id??null,lastRejection:null}}
    }),dot:null,batches:[]}
  }
  function postMessage(s:Session,body:any) {
    const text=typeof body?.text==='string'?body.text.trim():''
    const files=body?.attachments??[]
    if((body?.role&&body.role!=='user')||!Array.isArray(files)||files.length>10||(!text&&!files.length))
      return invalid('消息格式无效')
    const attachments:Record<string,string>[]=[]
    for(const f of files){
      if(typeof f?.name!=='string'||!f.name.trim()||f.name.length>256)return invalid('附件名无效')
      const id='a-'+(++fileSeq).toString(16).padStart(32,'0')
      const item:Record<string,string>={id,name:f.name,kind:f.kind}
      if(f.kind==='text'&&typeof f.text==='string'&&f.text.trim())item.text=f.text
      else if(['image','audio'].includes(f.kind)&&f.data&&f.media_type){
        item.url='/sessions/'+s.id+'/attachments/'+id
        if(f.kind==='audio')item.media_type=f.media_type
        media.set(item.url,{body:Buffer.from(f.data,'base64'),headers:{'content-type':f.media_type}})
      } else return invalid('附件类型无效')
      attachments.push(item)
    }
    const message={id:'m-'+(++messageSeq).toString(16).padStart(12,'0'),role:'user',text:text||'',
      created_at:at+messageSeq,...attachments.length?{attachments}:{}}
    s.messages.push(message)
    return response(message,201)
  }
  function task(pid:string,draft:boolean,body:any) {
    if(draft?!keys(body,['sessionId','messageId','baseRunId'],['partId','baseMode']):
      !keys(body,['title','requirements','acceptance','requestId','baseRunId','source','workflowId'],['partId','baseMode','requireLatestSource']))
      return invalid('任务卡字段与接口不符')
    if(body.baseRunId!==null&&(typeof body.baseRunId!=='string'||!body.baseRunId||body.baseRunId.length>120))
      return invalid('请选择有效的起始版本')
    if(Object.hasOwn(body,'baseMode')&&(body.baseMode!=='working-directory'||body.baseRunId!==null))
      return invalid('在项目工作目录开发时不能同时选择历史版本')
    if(body.baseMode&&!folders.has(pid))return invalid('请先为项目关联工作目录')
    const source=draft?body:body.source
    const session=sessions.find(s=>s.id===source?.sessionId&&s.projectId===pid)
    if(!session)return invalid('所选会话不属于这个项目',404)
    const users=session.messages.filter(m=>m.role==='user')
    const msg=users.find(m=>m.id===source.messageId)
    if(!msg||((draft||body.requireLatestSource)&&msg!==users.at(-1)))return invalid('请从当前会话的最新用户消息生成任务草稿')
    const template=templates.find(t=>t.id===(session.workflowId??'project-maintenance')&&t.enabled)
    if(!template)return invalid('工作流未启用')
    const workflow={id:template.id,name:template.name}
    if(draft){
      const origin=body.baseMode?{baseMode:body.baseMode,baseDirectory:folders.get(pid)}:{}
      if(/^(你好|hello)[!！。]?$/i.test(msg.text)&&!msg.attachments)
        return response({status:'needs_input',question:'你想在这个项目里推进什么任务？',workflow,...origin})
      return response({status:'ready',title:'调整首页',requirements:msg.text||'核对给定附件',acceptance:'首页标题清晰可见',
        source:{sessionId:session.id,messageId:msg.id,attachmentIds:msg.attachments?.map(f=>f.id)??[]},workflow,...origin})
    }
    if(Object.hasOwn(body,'requireLatestSource')&&typeof body.requireLatestSource!=='boolean')
      return invalid('确认对话草稿需要来源消息')
    if(!keys(source,['sessionId','messageId','attachmentIds'])||!Array.isArray(source.attachmentIds)||source.attachmentIds.length>40||
       source.attachmentIds.some((id:string)=>!users.slice(0,users.indexOf(msg)+1).some(m=>m.attachments?.some(a=>a.id===id)))||
       new Set(source.attachmentIds).size!==source.attachmentIds.length)return invalid('任务来源或附件选择无效')
    if(!/^[a-z0-9][a-z0-9-]{7,47}$/.test(body.requestId)||typeof body.requestId!=='string')return invalid('无效的任务请求 ID')
    if(body.workflowId!==template.id)return invalid('会话的工作流已变更，请重新确认任务')
    if(['title','requirements','acceptance'].some((k,i)=>typeof body[k]!=='string'||!body[k].trim()||body[k].length>[120,6000,4000][i]))
      return invalid('请填写完整任务卡')
    const key=pid+'/'+body.requestId
    if(starts.has(key))return starts.get(key)
    if(workspace().projects.find(p=>p.id===pid)?.maintenance.activeRunId)
      return invalid('这个项目已有正在运行的任务，请等待本轮验收')
    const id=starts.size?'run-started-'+(starts.size+1):'run-started'
    const archiveId=starts.size?'session-archive-'+(starts.size+1):'session-archive'
    sessions.push({id:archiveId,projectId:pid,title:workflow.name,workflowId:null,runIds:[id],messages:[],journal:true})
    runs.unshift({id,title:body.title,task:'整理交付范围',status:'running',sessionId:archiveId,workflowId:template.id,
      taskSource:{sessionId:session.id,messageId:msg.id},startedAt:at+100,order:at+100,canRetry:false})
    const result=response({id,run_dir:'D:\\Fixture\\runs\\'+id,session_id:archiveId,project_id:pid,workflow_id:template.id,
      base_run_id:body.baseRunId,base_sha256:null,status:'running'},202)
    starts.set(key,result)
    return result
  }

  function api({method,path,query,body}:MockRequest):MockResponse|undefined {
    if(method==='GET'&&media.has(path))return media.get(path)
    const parts=path.split('/')
    if(parts.length>4)return
    const [,section,id,action]=parts
    const project=projects.find(p=>p.id===id)
    const session=sessions.find(s=>s.id===id)
    const run=runs.find(r=>r.id===id)
    if(method==='GET'){
      if(path==='/workspace')return response(workspace())
      if(path==='/projects')return response({projects})
      if(path==='/workflow-templates')return response({templates})
      if(path==='/workflows')return response({workflows:templates.map(({id,name,enabled})=>({id,name,enabled})),errors:[]})
      if(path==='/sessions')return response({sessions:sessions.map(sessionRecord)})
      if(section==='sessions'&&session){
        if(!action)return response(sessionRecord(session))
        if(action==='messages')return response({messages:session.messages})
        if(action==='briefs')return response({briefs:[]})
      }
      if(section==='projects'&&project){
        if(action==='source')return folders.has(id)?response({source:folders.get(id)}):invalid('找不到此项目的工作目录。',404)
        if(action==='versions'&&path.endsWith('versions'))return response({configured:false,versions:[]})
        if(action==='repository')return response({entries:[{kind:'file',name:'README.md',size:8,modified:at}],head:null,readme:'README.md'})
        if(action==='repository-file'&&query.get('path')==='README.md')return {body:'Fixture '+id,headers:{'content-type':'text/plain'}}
      }
      if(section==='runs'&&run) {
        if(action==='artifacts')return response({artifacts:[]})
        if(action==='graph'){
          if(query.get('timeline')!=='1')return invalid('需要 timeline=1')
          const revision='fixture.1'
          const state={revision,executor_status:'running',finished:false}
          if(query.get('revision')===revision)return response({...state,unchanged:true,report_file:null})
          return response({...state,nodes:[{id:'w1',name:'项目主控',task:run.title,template:'root',depth:0,
            parent:null,status:'running',action:run.task,delivery:1,summary:'',tokens:0,cost_usd:null}],edges:[],
            timeline:[],last_ts:at,delivery:{root:'w1',verdict:null,summary:null,files:[],checks:[],handoffs:[],manifests:[],report_file:null}})
        }
      }
    }
    if(method==='POST') {
      if(path==='/projects'){
        if(!keys(body,['name','mode','source'])||!['empty','existing'].includes(body.mode)||typeof body.name!=='string'||!body.name.trim()||
            body.name.trim().length>50||!body.source)return invalid('请填写项目名称、起始内容和工作目录')
        const id=projects.length===2?'gamma':'gamma-'+projects.length
        const item={id,name:body.name.trim(),created_at:at+11}
        projects.push(item)
        folders.set(item.id,body.source)
        return response(item,201)
      }
      if(path==='/sessions'){
        if(!projects.some(p=>p.id===body?.project_id))return invalid('项目不存在',404)
        if(body.workflow_id!=null&&!templates.some(t=>t.enabled&&t.id===body.workflow_id))return invalid('工作流不存在或未启用')
        const next={id:'new-session-'+(++sessionSeq),projectId:body.project_id,title:body.title||'未命名会话',
          workflowId:body.workflow_id??null,runIds:[],messages:[]}
        sessions.unshift(next)
        return response(sessionRecord(next),201)
      }
      if(section==='sessions'&&session&&action==='messages')return postMessage(session,body)
      if(section==='projects'&&project){
        if(action==='task-start'||action==='task-draft')return task(id,action==='task-draft',body)
        if(action==='source'&&keys(body,['source'])&&typeof body.source==='string'){
          folders.set(id,body.source)
          return response({source:body.source})
        }
      }
    }
    if(method==='PATCH'&&section==='sessions'&&session&&!action&&keys(body,['workflow_id'])){
      if(body.workflow_id!=null&&!templates.some(t=>t.enabled&&t.id===body.workflow_id))return invalid('工作流不存在或未启用')
      session.workflowId=body.workflow_id
      return response({workflow_id:session.workflowId})
    }
  }
  return {api,workspace,sessions,runs,projects,folders}
}

// The host shell and API are served entirely by this interceptor. There is
// deliberately no fallback to a live server, including for unknown endpoints.
export async function hostFixture(page:Page,options:HostOptions={}){
  const state=service()
  const requests:MockRequest[]=[],unexpected:string[]=[],opened:string[]=[]
  const origin=options.secure===false?'http://workbench.test':hostOrigin
  const files=resolve(process.env.FORCHAT_TEST_BUILD||'dist-forchat')
  const folder=options.folder===undefined?'D:\\Fixture\\新任务':options.folder
  await page.context().routeWebSocket('**/*',socket=>socket.close())
  await page.context().route('**/*',async route=>{
    const req=route.request(),method=req.method(),url=new URL(req.url()),path=url.pathname
    const reject=async()=>{
      unexpected.push(method+' '+url.href)
      await route.fulfill({status:404,json:{error:'未模拟请求 '+path}})
    }
    if(url.origin!==origin)return reject()
    if(method==='GET'&&path.startsWith('/ui/')){
      const local=path.slice(4)||'index.html'
      if(!/^(index\.html|assets\/[-A-Za-z0-9_.]+\.(?:js|css|woff2|png|svg))$/.test(local))return reject()
      const content=await readFile(resolve(files,local))
      const contentType=local.endsWith('.html')?'text/html; charset=UTF-8':local.endsWith('.css')?'text/css':'text/javascript'
      await route.fulfill({body:content,contentType})
      return
    }
    if(path==='/favicon.ico')return route.fulfill({status:204})
    const headers=req.headers()
    let body:any
    if(req.postData())try{body=req.postDataJSON()}catch{body=req.postData()}
    const ctx={method,path,body,query:url.searchParams,headers}
    requests.push(ctx)
    if(method!=='GET'&&headers.origin&&headers.origin!==origin)return reject()
    const result=(await options.api?.(ctx))??state.api(ctx)
    if(!result)return reject()
    await route.fulfill(result)
  })
  await page.exposeBinding('recordOpenedFixtureProject',({frame},projectId:string)=>{
    const url=new URL(frame.url())
    if(frame!==page.mainFrame()||url.origin!==origin||!['/ui/','/ui/index.html'].includes(url.pathname))
      throw Error('目录操作仅供主窗口使用')
    opened.push(projectId)
  })
  await page.addInitScript(({origin,folder,electron})=>{
    if(window.top!==window||location.origin!==origin||!location.pathname.startsWith('/ui/'))return
    // The desktop uses a trusted loopback origin, but the reserved .test
    // domain lacks randomUUID over HTTP. Do not touch application storage.
    if(!crypto.randomUUID)Object.defineProperty(crypto,'randomUUID',{value:()=>{
      const a=crypto.getRandomValues(new Uint8Array(16))
      a[6]=(a[6]&15)|64;a[8]=(a[8]&63)|128
      return [...a].map((v,i)=>([4,6,8,10].includes(i)?'-':'')+v.toString(16).padStart(2,'0')).join('')
    }})
    if(electron)Object.defineProperty(window,'forchat',{value:Object.freeze({isElectron:true,
      chooseProjectFolder:async()=>folder,
      openProjectFolder:(id:string)=>(window as any).recordOpenedFixtureProject(id),
    })})
  },{origin,folder,electron:options.electron!==false})
  const goto=async(query='')=>{await page.goto(origin+'/ui/'+query)}
  return {...state,goto,requests,unexpected,opened,origin,folder}
}
