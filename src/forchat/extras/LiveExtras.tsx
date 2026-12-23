import {useEffect,useState} from 'react'
import {ArrowRight, BookOpen, ChevronRight, Copy, FolderSearch, History, Puzzle, Repeat2, Search} from 'lucide-react'
import {Workspace} from '../../workspace/Workspace'
import {Glyph} from '../../shared/Glyph'
import {copyText,menuFor} from '../../shared/context'
import {segment} from '../api'
import type {Raw} from '../types'
import {caption,Notice,record,records,useRead,when} from './read'
import {parseLifecycle,PluginLifecycle} from './PluginLifecycle'
import {LiveKnowledge} from './LiveKnowledge'
import '../../workspace/modules.css'
import '../../extensions/extensions.css'
import './extras.css'

interface Props {
  page:'knowledge'|'plugins'
  pluginId?:string
  catalog?:boolean
  projectId?:string
  selectPlugin:(id:string)=>void
  selectScope:(projectId?:string)=>void
}

// GET /plugins and /plugins/policy both start enabled process plugins on
// this server. A read-only inspection uses only the static manifest route.
const validId=(id:string)=>/^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/.test(id)&&id!=='policy'&&caption(id)===id
const capabilities:Record<string,string>={
  ingest:'接收输入',tool:'工具',tools:'工具集',ui:'界面',workflow:'工作流',provider:'服务提供方',service:'服务',agent:'Agent',
}
const permissions:Record<string,string>={
  network:'网络',filesystem:'文件系统',clipboard:'剪贴板',browser:'浏览器',process:'进程',screen:'屏幕',
  input:'键盘与鼠标',audio:'音频',camera:'摄像头',secrets:'凭据',
}
const eventTypes:Record<string,string>={
  text:'文本',image:'图片',selection:'文本选区',page:'网页',video:'视频',webhook:'Webhook',schedule:'定时',message:'消息',
}
function names(items:unknown,labels:Record<string,string>) {
  if(!Array.isArray(items))return '未提供'
  if(!items.length)return '无'
  return items.map(item=>typeof item==='string'&&Object.hasOwn(labels,item)?labels[item]:'未知').join('、')
}
function yesNo(value:unknown) {
  return value===true?'开启':value===false?'关闭':'未提供'
}

function pluginInfo(data:Raw) {
  const manifest=record(data.manifest)
  const settings=record(data.settings??{})
  if(data.id!==manifest.id||typeof data.id!=='string'||!validId(data.id)||!caption(manifest.name))throw Error()
  const version=caption(manifest.version)
  const lifecycle=parseLifecycle(data,manifest)
  const fields=[
    ...lifecycle?.fields??[],
    ['提供的能力',names(manifest.capabilities,capabilities)],
    ...Array.isArray(manifest.triggers)&&manifest.triggers.length?[['触发事件',names(manifest.triggers,eventTypes)]]:[],
    ['声明权限',names(manifest.permissions??[],permissions)],
    ['已授权',names(lifecycle?.granted??settings.grants,permissions)],
    ...!lifecycle?[['信任此插件',yesNo(settings.trusted)],['自动执行',yesNo(settings.auto_execute)]]:[],
  ]
  return {name:caption(manifest.name),id:data.id,version,description:caption(manifest.description),fields,lifecycle}
}

function pluginCatalog(data:Raw) {
  return records(data.plugins).filter(row=>typeof row.id==='string'&&validId(row.id)).map(pluginInfo)
}

function Plugin({id,serial,refresh,selectPlugin,showHistory,catalog}:{
  id?:string;serial:number;refresh:()=>void;selectPlugin:(id:string)=>void;showHistory:()=>void;catalog?:boolean
}) {
  const [filter,search]=useState(!catalog&&id&&validId(id)?id:'')
  const requested=id&&validId(id)
  const all=useRead(catalog?'/plugins/catalog/manifests':null,pluginCatalog,serial)
  const single=useRead(!catalog&&requested?'/plugins/'+segment(id):null,pluginInfo,serial)
  const result=catalog?all.result?.find(row=>row.id===id):single.result
  const error=catalog?all.error??(id&&all.result&&!result?'此插件已移除或无法访问。':undefined):single.error
  const invalid=!!id&&!requested
  const submit=filter.trim()
  const wrongPlugin=result&&result.id!==id
  const rows=all.result?.filter(p=>(p.id+' '+p.name).toLocaleLowerCase().includes(submit.toLocaleLowerCase()))
  return <>
    {catalog?<div className="mod-rail host-plugin-search">
      {id?<button className="mod-button" onClick={()=>selectPlugin('')}>全部插件</button>:
       <label className="mod-search" data-no-context>
        <Search size={15}/><input type="search" aria-label="搜索已安装插件" placeholder="查找插件名称或 ID"
          value={filter} onChange={e=>search(e.target.value)}/>
       </label>}
    </div>:<form className="mod-rail host-plugin-search" onSubmit={e=>{
      e.preventDefault()
      if(validId(submit)&&submit!==id)selectPlugin(submit)
    }}>
      <label className="mod-search" data-no-context>
        <Search size={15}/><input aria-label="插件 ID" placeholder="输入插件 ID" maxLength={80}
          value={filter} onChange={e=>search(e.target.value)}/>
      </label>
      {submit!==id&&<button className="mod-button" disabled={!validId(submit)}><FolderSearch size={15}/>查看插件</button>}
    </form>}
    <div className="mod-body host-plugin">
      {catalog&&!id?(!rows?<Notice retry={refresh} error={error}/>:!rows.length?
        <p className="mod-empty">{submit?'没有找到匹配的插件':'暂无已安装插件'}</p>:
        rows.map(p=><button className="mod-row" key={p.id} onClick={()=>selectPlugin(p.id)}>
          <Puzzle size={17}/><span className="mod-row-copy">
            <b className="truncate">{p.name}</b><small className="truncate">{p.id}{p.version?' · v'+p.version:''}</small>
          </span><ChevronRight size={15}/>
        </button>)):
        invalid||submit&&!validId(submit)?<p className="mod-empty" role="alert">请输入有效的插件 ID。</p>:
        !id?<div className="mod-empty"><Puzzle size={30}/><p>输入插件 ID 查看能力和权限，或从触发记录中选择来源插件。</p>
          <button className="mod-button" onClick={showHistory}><History size={15}/>查看触发记录</button>
        </div>:
        error||!result||wrongPlugin?<Notice retry={refresh} error={wrongPlugin?'插件标识不匹配。':error}/>:<>
          <div className="host-plugin-title" onContextMenu={e=>menuFor(e,[
            {label:'复制插件名称',icon:Copy,action:()=>copyText(result.name)},
            {label:'复制插件 ID',icon:Copy,action:()=>copyText(result.id)},
          ])}>
            <Glyph glyph="chip"/><div><h2>{result.name}</h2>
              <small className="mod-muted">{result.id}{result.version?' · v'+result.version:''}</small>
            </div>
          </div>
          {result.description&&<p>{result.description}</p>}
          <dl>{result.fields.map(([name,value])=><div key={name}>
            <dt>{name}</dt><dd>{value}</dd>
          </div>)}</dl>
          {result.lifecycle&&<PluginLifecycle key={result.id} id={result.id} info={result.lifecycle} read={refresh}/>}
        </>}
    </div>
  </>
}

const actions:Record<string,string>={inbox:'收件箱',dot:'交给 Dot',workflow:'启动工作流'}
const sources:Record<string,string>={browser:'浏览器',webhook:'Webhook',schedule:'定时'}
const statusNames:Record<string,string>={
  done:'已处理',failed:'失败',processing:'处理中',running:'执行中',waiting:'等待中',queued:'排队中',pending:'待处理',
  ignored:'已忽略',rejected:'已拒绝',dispatched:'已派发',received:'已接收',cancelled:'已取消',
}
function label(names:Record<string,string>,key:unknown) {
  return typeof key==='string'&&Object.hasOwn(names,key)?names[key]:'未知'
}
function readRules(data:Raw) {
  return records(data.rules).map(row=>{
    if(!caption(row.name)||typeof row.id!=='string')throw Error()
    const schedule=row.source==='schedule'&&typeof row.time==='string'&&/^\d\d:\d\d$/.test(row.time)
      ?(row.weekdays_only?'工作日 ':'每天 ')+row.time:''
    return {id:row.id,title:caption(row.name),origin:label(sources,row.source),time:schedule,
      destination:[label(actions,row.action),row.action==='workflow'?caption(row.workflow):''].filter(Boolean).join(' · '),
      state:yesNo(row.enabled)}
  })
}
function readEvents(data:Raw) {
  return records(data.events).map(row=>{
    if(typeof row.id!=='string')throw Error()
    const plugin=caption(row.plugin_id)
    return {id:row.id,title:caption(row.rule_name)||plugin||'触发事件',
      origin:validId(plugin)?plugin:'',time:when(row.created_at),detail:[label(eventTypes,row.type),caption(row.run_id)].filter(Boolean).join(' · '),
      state:label(statusNames,row.status)}
  })
}

type Tab='plugin'|'rules'|'events'
const tabs:Record<Tab,string>={plugin:'插件详情',rules:'触发器',events:'触发记录'}
function Plugins({pluginId,selectPlugin,catalog}:Pick<Props,'pluginId'|'selectPlugin'|'catalog'>) {
  const [tab,choose]=useState<Tab>('plugin')
  const [serial,increment]=useState(0)
  const refresh=()=>increment(n=>n+1)
  useEffect(()=>choose('plugin'),[pluginId])
  const rules=useRead(tab==='rules'?'/triggers/rules':null,readRules,serial)
  const events=useRead(tab==='events'?'/triggers/events':null,readEvents,serial,2_000)
  const header=<>
    <div className="mod-head"><h1>插件</h1></div>
    <div className="mod-rail">
      <div className="switcher" role="group" aria-label="插件功能">
        {(Object.keys(tabs) as Tab[]).map(key=><button key={key} aria-pressed={tab===key}
          onClick={()=>choose(key)}>{tabs[key]}</button>)}
      </div>
    </div>
  </>
  function inspect(id:string) {
    choose('plugin')
    if(pluginId!==id)selectPlugin(id)
  }
  const content=tab==='plugin'?<Plugin id={pluginId} catalog={catalog} key={pluginId} serial={serial} refresh={refresh} selectPlugin={inspect}
    showHistory={()=>choose('events')}/>:
    <div className="mod-body host-trigger-list">
      {tab==='rules'?(!rules.result?<Notice error={rules.error} retry={refresh}/>:
       !rules.result.length?<p className="mod-empty">暂无触发器</p>:
        rules.result.map(rule=><div className="mod-row" key={rule.id} onContextMenu={e=>menuFor(e,[
          {label:'复制触发器名称',icon:Copy,action:()=>copyText(rule.title)},
        ])}>
          <Repeat2 size={17}/><span className="mod-row-copy">
            <b className="truncate">{rule.title}</b>
            <small><span>{rule.origin} {rule.time}</span><ArrowRight size={12}/><span className="truncate">{rule.destination}</span></small>
          </span><small className="mod-muted">{rule.state}</small>
        </div>)):
        !events.result?<Notice error={events.error} retry={refresh}/>:
        !events.result.length?<p className="mod-empty">暂无触发记录</p>:
        events.result.map(item=><div className="mod-row" key={item.id} onContextMenu={e=>menuFor(e,[
          ...(item.origin?[{label:'查看来源插件',icon:Puzzle,action:()=>inspect(item.origin)}]:[]),
          {label:'复制名称',icon:Copy,action:()=>copyText(item.title)},
        ])}>
          <BookOpen size={17}/><span className="mod-row-copy">
            <b className="truncate">{item.title}</b>
            <small className="truncate">{item.time}　{item.detail}</small>
          </span>
          <small className="mod-muted">{item.state}</small>
          {item.origin&&<button className="mod-button" title={item.origin} aria-label={'查看来源插件 '+item.origin}
            onClick={()=>inspect(item.origin)}>来源插件<ChevronRight size={14}/></button>}
        </div>)}
    </div>
  return <Workspace header={header} panels={[{id:'host-plugins',content}]}/>
}

export function LiveExtras({page,pluginId,projectId,selectPlugin,selectScope,catalog}:Props) {
  return page==='plugins'?<Plugins pluginId={pluginId} catalog={catalog} selectPlugin={selectPlugin}/>:
    <LiveKnowledge key={projectId} projectId={projectId} selectScope={selectScope}/>
}
