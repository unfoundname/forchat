import {useRef,useState} from 'react'
import {Activity,ChevronDown,ExternalLink,History,Square,Timer} from 'lucide-react'
import {Dialog} from '../../shared/ui'
import {errorText,post} from '../api'
import {workspaceURL,type Endpoint,type LiveService,type ServiceStatus} from './workspace'

type Props={project:string;status?:ServiceStatus;browse:(url:string)=>void;select?:(id:string)=>void
  openRun:(id:string)=>void;changed?:()=>void;terminalFor?:(item:LiveService)=>undefined|(()=>void)}

const controlled=(s:LiveService)=>s.source!=='worker'&&s.source!=='run'
const when=(time:number)=>new Date(time*1000).toLocaleTimeString('zh-CN',{hour12:false})
const ports=(s:LiveService)=>s.members.flatMap(c=>c.ports.map(p=>p.port)).join('、')
function duration(minutes:number){
  if(minutes<1)return '不足 1 分钟'
  if(minutes<60)return minutes+' 分钟'
  return Math.floor(minutes/60)+' 小时'+(minutes%60?' '+minutes%60+' 分钟':'')
}

export function Endpoints({items,browse,url}:{items:Endpoint[];browse:Props['browse'];url?:string}){
  return <>{items.map(({host,port,protocol})=>{
    const plain=host==='::'?'::1':host==='0.0.0.0'?'127.0.0.1':host
    const label=(host.includes(':')?'['+host+']':host)+':'+port
    const key=protocol+'-'+label
    if(protocol==='UDP')return <small key={key} title="UDP 绑定地址">UDP {label}</small>
    const target=url&&new URL(url).port===String(port)?url:
      'http://'+(plain.includes(':')?'['+plain+']':plain)+':'+port+'/'
    return <button key={key} title={'在浏览器打开 '+target} onClick={()=>browse(target)}>
      {label}<ExternalLink size={12}/></button>
  })}</>
}

function caption(item:LiveService){
  if(item.source==='version')return '版本预览 · '+item.owner.slice(0,12)
  if(!controlled(item))return item.owner+(item.source==='worker'?' · 随 Worker 结束':' · 随运行结束')
  return item.owner
}


export function useStopServices(project:string,changed?:()=>void){
  const [error,warn]=useState('')
  const [pending,busy]=useState(false)
  const lock=useRef(false)
  async function stop(items:LiveService[],batch=false){
    if(lock.current)return
    lock.current=true;busy(true);warn('')
    try{
      await post(workspaceURL(project)+'services',{action:batch?'stopLong':'stop',ids:items.map(r=>r.id)})
      changed?.()
    }catch(e){warn(errorText(e))}
    finally{lock.current=false;busy(false)}
  }
  return {stop,error,pending}
}

export function Services({project,status,browse,select,openRun,changed,terminalFor}:Props){
  const [target,confirm]=useState<LiveService>()
  const [history,expand]=useState(false)
  const {stop,error,pending}=useStopServices(project,changed)
  const rows=status?.services??[]
  const recent=status?.recent??[]
  const eligible=rows.filter(r=>controlled(r)&&r.longRunning&&!r.endsTerminal&&!r.stopping)
  const stale=target&&!rows.some(r=>r.id===target.id&&!r.stopping)
  if(!rows.length&&!recent.length&&!status?.error&&!error&&!target)return null
  return <section className="fc-services" aria-label="项目服务">
    {rows.length>0&&<header><Activity size={15}/><b>监听服务</b><small>{rows.length}</small>
      <div className="spacer"/>
      {eligible.length>0&&<button className="mod-button fc-long-stop" onClick={()=>void stop(eligible,true)}
        disabled={pending||!!status?.error} title={'停止本项目运行满 '+status?.longMinutes+' 分钟的手动服务，保留 Worker、终端和新服务'}>
        停止长时服务 ({eligible.length})</button>}</header>}
    {(error||status?.error)&&<p className="dev-error" role="alert">{error||status?.error}</p>}
    {rows.map(item=>{
      const label=caption(item),title=label+' · '+ports(item)
      const terminal=terminalFor?.(item)
      const jump=terminal??(item.run?()=>openRun(item.run!):item.channel&&select?()=>select(item.channel!):undefined)
      return <article key={item.id} data-long={item.longRunning} aria-label={title}>
        <div className="dev-line">
          <span className="dev-state" data-state={item.error?'failed':item.stopping?'stopping':'running'}/>
          {jump?<button title={terminal?'查看 Worker 终端':item.run?'查看运行拓扑':'查看任务输出'} className="fc-service-link truncate"
            onClick={jump}>{label}</button>:<b className="truncate">{label}</b>}
          <span className="spacer"/>
          <small className="fc-elapsed" title={'首次检测于 '+when(item.since)+'，运行满 '+status?.longMinutes+' 分钟后标记'}>
            {item.longRunning&&<Timer size={13}/>}{duration(item.ageMinutes)}</small>
          {item.stopping?<small>正在停止</small>:controlled(item)&&
            <button className="mod-button fc-service-stop" aria-label={'停止服务 '+title}
              title={item.endsTerminal?'停止监听并结束此 PowerShell':'停止服务 '+title}
              disabled={pending||!!status?.error} onClick={()=>item.endsTerminal?confirm(item):void stop([item])}>
              <Square size={12}/>停止</button>}
        </div>
        <div className="fc-proc-list">{item.members.map(member=><div key={member.key}>
          <small>{member.name}{member.pid?' · PID '+member.pid:''}</small>
          <Endpoints items={member.ports} browse={browse} url={item.url}/>
        </div>)}</div>
        {item.error&&<p className="dev-error" role="alert">{item.error}</p>}
      </article>
    })}
    {recent.length>0&&<div className="fc-service-history">
      <button onClick={()=>expand(!history)} aria-expanded={history}>
        <History size={13}/><span className="truncate">{recent[0].reason} · {recent[0].ports.join('、')}</span>
        <ChevronDown size={13}/></button>
      {history&&recent.map((r,n)=><p key={n}>{when(r.at)}　{r.owner} · {r.ports.join('、')} · {r.reason}</p>)}
    </div>}
    {target&&<Dialog label="结束监听中的终端" className="dev-dialog" dismiss={()=>confirm(undefined)}>
      <p>{caption(target)} 自身正在监听端口 {ports(target)}。结束这个终端会清除它的变量和子进程。</p>
      {stale&&<p role="alert">服务已经变化，请关闭后重新选择。</p>}
      <footer><button className="mod-button" onClick={()=>confirm(undefined)}>取消</button>
        <button className="mod-button primary" disabled={pending||stale||!!status?.error}
          onClick={()=>{void stop([target]);confirm(undefined)}}>结束终端</button></footer>
    </Dialog>}
  </section>
}
