import {useEffect,useLayoutEffect,useMemo,useRef,useState,type KeyboardEvent} from 'react'
import {Activity,ArrowUp,ChevronsUpDown,CircleStop,Copy,Eraser,Network,Pause,
  Play,Plus,RotateCcw,Square,SquareTerminal,Trash2,X} from 'lucide-react'
import {Dialog,IconButton,Menu} from '../../shared/ui'
import {copyText} from '../../shared/context'
import {controlLabel,online,statusName,useConsole,type Channel,type Line,type WorkerSpace} from './workspace'
import {segment} from '../api'
import {useRecordSync} from '../records/useRecordSync'
import {Endpoints,Services,useStopServices} from './Services'
import './development.css'

type Props={project:string;dirty?:boolean;space?:WorkerSpace;choices?:WorkerSpace[];projectHome?:()=>void;active:boolean;showJobs:(id?:string)=>void;showTerminal:(id?:string)=>void
  openRun:(run:string)=>void;browse:(url:string)=>void;initial?:{id:string;tick:string};jobs?:boolean}
type Service=ReturnType<typeof useConsole>
const commandRef=(r:Channel)=>({id:r.id,generation:r.generation})
const clock=(at:number)=>new Date(at*1000).toLocaleTimeString('zh-CN',{hour12:false})
const bits=(s:string)=>s.split(/[\\/]/).filter(Boolean)
function locationLabel(row:Channel){
  const parts=bits(row.cwd)
  const i=parts.lastIndexOf('.worktrees')
  if(i<0||!row.worker)return row.cwd
  const tail=parts.slice(i+1)
  return ['工作树',tail[0]?.slice(0,8),...tail.slice(1)].filter(Boolean).join(' / ')
}
const title=(script:string)=>script.trim().split('\n')[0].slice(0,70)
const strip=(value:string)=>value.replace(/\x1b\][^\x07]*(?:\x07|\x1b\\)/g,'')
  .replace(/\x1b\[[\d;:?]*[ -/]*[@-~]/g,'').replace(/^.*\r(?!\n)/gm,'')

function Output({lines,channel}:{lines:Line[];channel:Pick<Channel,'background'|'cwd'|'terminalLabel'>}){
  const node=useRef<HTMLPreElement>(null)
  const follow=useRef(true)
  const chunks=useMemo(()=>{
    const groups:Line[]=[]
    for(const line of lines){
      const previous=groups.at(-1)
      if(line.text==='\n'&&previous?.text.endsWith('\n'))continue
      if(previous&&previous.kind===line.kind&&!line.cwd&&previous.text.length<8192)previous.text+=line.text
      else groups.push({...line})
    }
    return groups
  },[lines])
  useLayoutEffect(()=>{
    const panel=node.current
    if(panel&&follow.current)panel.scrollTop=panel.scrollHeight
  },[lines])
  return <pre className="fc-console-output" data-scroll aria-label={channel.background?'运行日志':'终端输出'} tabIndex={0} ref={node}
    onScroll={e=>{const el=e.currentTarget;follow.current=el.scrollHeight-el.scrollTop-el.clientHeight<32}}>
    {chunks.map(chunk=><span key={chunk.seq} data-kind={chunk.kind} title={chunk.cwd}>{strip(chunk.text)}</span>)}
    {!chunks.length&&<span data-kind="info">{channel.background?'等待进程输出…':(channel.terminalLabel??'PowerShell')+' · '+channel.cwd+'\n'}</span>}
  </pre>
}

function ProcessList({row,browse,service,jobs,project}:Pick<Props,'browse'|'jobs'|'project'>&{row:Channel;service:Service}){
  const [target,choose]=useState<Channel['children'][number]>()
  const {stop,pending,error}=useStopServices(project)
  const children=row.children?.filter(c=>!jobs||!c.ports.length)
  if(!children?.length)return null
  return <div className="fc-proc-list" data-scroll>
    {children.map(child=>{
      const listener=service.status?.services.find(item=>item.channel===row.id&&item.members.some(m=>m.key===child.key))
      return <div key={child.key}>
      <span>{child.name}</span><small>PID {child.pid}</small>
      <Endpoints items={child.ports} browse={browse}/>
      {row.worker?null:listener&&!listener.endsTerminal?<button className="dev-stop-child" onClick={()=>void stop([listener])}
        aria-label={'停止服务 '+child.pid} disabled={pending||listener.stopping||!!service.status?.error}>
        {listener.stopping?'正在停止':'停止'}</button>:
        child.pid!==row.pid&&!row.background&&!online(row)&&<button className="dev-stop-child" onClick={()=>choose(child)}
        aria-label={'停止子进程 '+child.pid} disabled={service.busy}>停止</button>}
    </div>})}
    {error&&<p className="dev-error" role="alert">{error}</p>}
    {target&&<Dialog label="停止子进程" className="dev-dialog" dismiss={()=>choose(undefined)}>
      <p>将结束 {target.name}（PID {target.pid}）和它的子进程。保留当前终端会话。</p>
      <footer><button className="mod-button" onClick={()=>choose(undefined)}>取消</button>
        <button className="mod-button primary" onClick={()=>{
          void service.send({action:'stopChild',...commandRef(row),child:target.key});choose(undefined)
        }}>确认停止</button></footer>
    </Dialog>}
  </div>
}

function Input({row,service,onJob,buffers}:{row:Channel;service:Service;onJob:(id:string)=>void;buffers:Map<string,string>}){
  const [text,setText]=useState(()=>buffers.get(row.id)??'')
  function type(value:string){
    if(!online(row)&&value)buffers.set(row.id,value)
    else buffers.delete(row.id)
    setText(value)
  }
  const prompt=useRef<HTMLTextAreaElement>(null)
  const index=useRef(-1),stash=useRef('')
  const {history,busy,send}=service
  const running=online(row)
  const noInput=running&&row.canInput===false
  const shell=row.terminalLabel??'PowerShell'
  const disabled=busy||row.state==='stopping'||service.disconnected
  useLayoutEffect(()=>{prompt.current?.focus({preventScroll:true})},[row.id])
  async function execute(background=false){
    if(disabled||noInput||!running&&!text.trim())return
    const result=await send(running?{action:'input',...commandRef(row),text}:
      {action:background?'background':'run',id:row.id,command:text,...row.worker?{generation:row.generation}:{},
        ...background?{name:title(text)}:{}})
    if(result){
      type('');index.current=-1
      if(background)onJob(result.id)
      else requestAnimationFrame(()=>prompt.current?.focus())
    }
  }
  const interrupt=()=>send({action:'interrupt',...commandRef(row)})
  function key(e:KeyboardEvent<HTMLTextAreaElement>){
    if(e.nativeEvent.isComposing)return
    if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();if(!row.worker||!e.altKey)void execute(!running&&e.altKey);return}
    if(e.ctrlKey&&e.key.toLowerCase()==='c'&&e.currentTarget.selectionStart===e.currentTarget.selectionEnd){
      if(running){e.preventDefault();void interrupt()}
      else{type('');index.current=-1}
      return
    }
    if(!row.worker&&e.ctrlKey&&e.key.toLowerCase()==='l'){e.preventDefault();void send({action:'clear',id:row.id});return}
    if(running||text.includes('\n')||!history.length||!['ArrowUp','ArrowDown'].includes(e.key))return
    e.preventDefault()
    if(index.current<0)stash.current=text
    index.current=Math.min(history.length-1,Math.max(-1,index.current+(e.key==='ArrowUp'?1:-1)))
    type(index.current<0?stash.current:history[history.length-1-index.current])
    requestAnimationFrame(()=>{const el=prompt.current;if(el)el.selectionStart=el.selectionEnd=el.value.length})
  }
  return <div className="fc-prompt">
    <div className="fc-prompt-line">
      <b title={row.cwd}>{running?'输入':!row.terminalProvider||row.terminalProvider==='powershell'?'PS':'>'}</b>
      <textarea aria-label={shell+' 输入'} spellCheck={false} ref={prompt} rows={1} value={text}
        placeholder={noInput?'正在执行命令…':running?'发送输入到正在运行的程序':'输入 '+shell+' 命令'} readOnly={disabled||noInput}
        title={noInput?'Ctrl+C 中断':running?'Enter 发送输入 · Ctrl+C 中断':'Enter 执行 · Shift+Enter 换行 · ↑ ↓ 历史'+(row.worker?'':' · Alt+Enter 后台运行')}
        onKeyDown={key} onChange={e=>{type(e.target.value);index.current=-1}}/>
      <IconButton label={running?'发送输入':'执行命令'} icon={ArrowUp} size={17} className="fc-prompt-send"
        disabled={disabled||!running&&!text.trim()} onClick={()=>void execute()}/>
    </div>
    <div className="dev-line fc-prompt-meta">
      <small className="truncate" title={row.cwd}>{locationLabel(row)}</small>
      {running?<button className="mod-button" title="中断当前命令 · Ctrl+C" onClick={()=>void interrupt()} disabled={disabled}>
        <CircleStop size={15}/>中断</button>:
        !row.worker&&<button className="mod-button" title="在后台运行 · Alt+Enter" disabled={disabled||!text.trim()}
          onClick={()=>void execute(true)}><Activity size={15}/>后台运行</button>}
    </div>
  </div>
}

function SessionSelector({rows,current,select,spaces,home}:{rows:Channel[];current:Channel;select:(next:string)=>void
  spaces?:WorkerSpace[];home?:()=>void}){
  return <Menu label="选择终端" align="left" className="mod-button dev-session-select" choices={spaces?[{key:'home',label:'项目终端',action:()=>home?.()},...spaces.filter(s=>s.terminal).map(s=>({
    label:s.name+' · '+controlLabel[s.control]+' · '+s.run.slice(-6)+' / '+s.delivery,key:s.id,
    selected:s.id===current.id,action:()=>select(s.id)
  }))]:rows.map(r=>({
    label:r.control?r.name+' · '+controlLabel[r.control]+' · '+r.run?.slice(-6)+' / '+r.delivery:
      r.name+' · '+(bits(r.cwd).at(-1)||r.cwd),key:r.id,selected:r.id===current.id,action:()=>select(r.id),
  }))}><SquareTerminal size={16}/><span className="truncate">{current.name}</span><ChevronsUpDown size={14}/></Menu>
}

function Control({row,service,openRun,dirty}:{dirty?:boolean;row:Channel;service:Service;openRun:Props['openRun']}){
  if(!row.control||!row.run)return null
  const action=(op:string)=>void service.send({action:op,...commandRef(row)})
  const disabled=service.busy||!!service.disconnected
  const manual=row.control==='operator'
  return <div className="fc-handoff" data-control={row.control}>
    <div className="dev-line">
      <span className="fc-ownership" role="status">{controlLabel[row.control]}</span>
      <button className="mod-button" title={'查看运行拓扑 · '+row.run} onClick={()=>openRun(row.run!)}>
        <Network size={13}/>{row.run.slice(-6)} · 第 {row.delivery} 轮</button>
      <div className="spacer"/>
      {row.control==='worker'&&row.canTakeOver&&<button className="mod-button primary"
        onClick={()=>action('takeOver')} disabled={disabled}><Pause size={14}/>暂停并接管</button>}
      {row.control==='requested'&&<>
        <button className="mod-button" onClick={()=>action('release')} disabled={disabled}>取消接管</button>
        {row.canInterrupt&&row.state==='running'&&<button className="mod-button" disabled={disabled}
          onClick={()=>action('interrupt')}><CircleStop size={14}/>中断命令</button>}
      </>}
      {manual&&<button className="mod-button primary" disabled={disabled||online(row)||dirty}
        title={dirty?'先保存或放弃此工作树中的编辑':online(row)?'请先等手动命令结束或中断命令':'将当前目录和环境交还给 Worker'}
        onClick={()=>action('release')}><Play size={14}/>交还并继续</button>}
    </div>
    {manual&&dirty&&<small>交还前，请先保存或放弃此工作树中未保存的编辑。</small>}
    {!manual&&<button className="fc-worker-cwd" title={'复制当前目录 · '+row.cwd} aria-label="复制当前目录"
      onClick={()=>void copyText(row.cwd)}><small className="truncate">{locationLabel(row)}</small><Copy size={12}/></button>}
    {row.control==='worker'&&row.readOnlyReason&&<small>{row.readOnlyReason}</small>}
  </div>
}

function State({channel}:{channel:Channel}){
  if(!channel.background&&!online(channel)&&channel.children?.length)
    return <span className="dev-state" data-state="running">子进程运行中</span>
  return <span className="dev-state" data-state={channel.state}>
    {channel.worker?'命令':''}{statusName[channel.state]}{channel.exitCode!=null&&!online(channel)?' · '+channel.exitCode:''}</span>
}

function Archived({space,active,openRun,jobs}:Pick<Props,'active'|'openRun'|'jobs'>&{space:WorkerSpace}){
  const history=useRecordSync({active:active&&!jobs,waitMs:0,
    path:'/runs/'+segment(space.run)+'/workers/'+segment(space.worker)+'/history?types=tool_result',
    parse(data){
      const {events}=data as {events:{tool:string;result:string;delivery:number}[]}
      return events.filter(e=>e.tool==='bash'&&e.delivery===space.delivery&&typeof e.result==='string')
        .map<Line>((e,seq)=>({seq,text:e.result+'\n\n',kind:'stdout'}))
    }})
  return <section className="dev-pane fc-console" aria-label={jobs?'后台进程':'项目终端'}>
    <header className="dev-toolbar">{jobs?<Activity size={16}/>:<SquareTerminal size={16}/>}
      <h2>{jobs?'后台进程':'历史命令摘要'}</h2><small>只读</small><span className="spacer"/>
      <button className="mod-button" onClick={()=>openRun(space.run)}><Network size={14}/>运行拓扑</button>
    </header>
    {jobs?<p className="dev-empty">本轮已结束，没有运行中的 Worker 服务。</p>:
      history.value?.length?<Output lines={history.value} channel={{background:false,cwd:space.directory}}/>:
        <p className="dev-empty" role="status">{history.error||(history.loading?'正在读取命令记录…':'本轮没有 bash 记录。')}</p>}
  </section>
}

export function ConsolePanel(props:Props){
  const {active,initial,jobs,project,space,showJobs,showTerminal,browse}=props
  const [selected,choose]=useState(initial?.id)
  const [closing,confirm]=useState<Channel>()
  const [starting,start]=useState(false)
  const buffers=useRef(new Map<string,string>())
  const service=useConsole(project,active&&!space?.archived,space?.id??selected,space)
  const {rows,send,current,busy,error,lines}=service
  const personal=rows.filter(r=>!r.background&&!r.worker)
  const agents=rows.filter(r=>r.worker)
  const terminals=[...personal,...agents.filter(r=>r.control!=='finished'),...agents.filter(r=>r.control==='finished').reverse()]
  const tasks=rows.filter(r=>!r.worker&&(r.background||r.children?.length||online(r)))
  const running=tasks.filter(r=>online(r)||!!r.children?.length)
  const selectedJob=tasks.find(t=>t.id===selected)
  const visible=jobs?selectedJob??tasks[0]:terminals.find(t=>t.id===selected)??terminals[0]
  useEffect(()=>{if(initial)choose(initial.id)},[initial])
  useEffect(()=>{if(visible&&visible.id!==selected&&visible.id!==current?.id)choose(visible.id)},[visible?.id,selected,current?.id])
  useEffect(()=>{if(active&&!jobs&&current?.id===visible?.id)requestAnimationFrame(()=>{
    document.querySelector<HTMLTextAreaElement>('.fc-prompt textarea')?.focus({preventScroll:true})
  })},[active,visible?.id])
  async function create(){
    const result=await send({action:'new'})
    if(result)choose(result.id)
  }
  async function close(){
    if(closing&&await send({action:'close',...commandRef(closing)})){
      buffers.current.delete(closing.id)
      choose(undefined)
    }
    confirm(undefined)
  }
  function switchTo(id:string){
    if(props.choices?.some(s=>s.id===id))showTerminal(id)
    else choose(id)
  }
  if(space?.archived)return <Archived space={space} jobs={jobs} active={active} openRun={props.openRun}/>
  if(jobs&&space)return <section className="dev-pane fc-console" aria-label="后台进程">
    <header className="dev-toolbar"><Activity size={17}/><h2>后台进程</h2><span className="spacer"/>
      {current&&<button className="mod-button" onClick={()=>showTerminal(space.id)}><SquareTerminal size={15}/>回到终端</button>}</header>
    {error&&<p className="dev-error" role="alert">{error}</p>}
    <div className="fc-jobs" data-scroll data-detail={!!current}>
      <Services project={project} status={service.status} browse={browse} openRun={props.openRun}
        terminalFor={()=>current?()=>showTerminal(current.id):undefined}/>
      {!service.status?.services.length&&!error&&<p className="dev-muted">此 Worker 暂无监听服务。</p>}
      {current&&<button className="fc-job" onClick={()=>showTerminal(current.id)}><SquareTerminal size={15}/>
        <span className="truncate"><b>{current.name}</b><small title={current.command}>{current.command}</small></span>
        <State channel={current}/></button>}
    </div>
    {current&&<>
      <div className="dev-line dev-status">{current.pid&&<small>{current.terminalLabel??'PowerShell'} PID {current.pid}</small>}</div>
      <ProcessList row={current} jobs project={project} browse={browse} service={service}/>
      <Output key={current.id} lines={lines} channel={current}/>
    </>}
  </section>
  if(space&&!current)return <div className="dev-empty" role="status"><SquareTerminal size={22}/>
    <p>{error||(!service.status?'正在定位 Worker 终端…':space.control==='finished'?'此轮没有可回看的终端记录':'等待该 Worker 首次执行 bash。')}</p></div>
  return <section className="dev-pane fc-console" aria-label={jobs?'后台进程':'项目终端'}>
    <header className="dev-toolbar">
      {jobs?<><Activity size={17}/><h2>后台进程</h2><small>{running.length} 项运行中</small></>:
        visible&&<SessionSelector rows={terminals} current={visible} select={switchTo}
          spaces={space?props.choices:undefined} home={props.projectHome}/>}
      <div className="spacer"/>
      {jobs?<button className="mod-button primary" disabled={!terminals.length||busy} onClick={()=>start(true)}><Plus size={15}/>启动进程</button>:
        <>{!space&&<IconButton label="新建终端" icon={Plus} disabled={busy} onClick={()=>void create()}/>}
          {!visible?.worker&&<IconButton label="清空终端输出" icon={Eraser} disabled={!visible||busy} onClick={()=>void send({action:'clear',id:visible?.id})}/>}
          <IconButton label="打开后台进程" icon={Activity} onClick={()=>showJobs()}/>
          {(!visible?.worker||visible.control==='finished')&&<IconButton label={visible?.worker?'移除终端记录':'结束终端'}
            icon={Trash2} disabled={!visible||busy} onClick={()=>confirm(visible)}/>}</>}
    </header>
    {error&&!starting&&<p className="dev-error" role="alert">{error}</p>}
    {!current&&!error&&<p className="dev-muted" role="status">正在连接终端…</p>}
    {jobs&&current&&<div className="fc-jobs" data-scroll data-detail={!!visible}>
      <Services project={project} status={service.status} browse={browse} select={choose} openRun={props.openRun}
        terminalFor={item=>{
          const terminal=agents.find(row=>item.space?row.id===item.space:row.run===item.run&&row.worker===item.owner&&row.control!=='finished')
          return terminal?()=>showTerminal(terminal.id):undefined
        }}/>
      {!!tasks.length&&!!service.status?.services.length&&<h3>任务与终端</h3>}
      {tasks.map(task=><button key={task.id} aria-current={task.id===visible?.id} className="fc-job" onClick={()=>choose(task.id)}>
        {task.background?<Activity size={16}/>:<SquareTerminal size={16}/>}
        <span className="truncate"><b>{task.name}</b><small title={task.cwd}>{task.command!==task.name?task.command:bits(task.cwd).slice(-2).join(' / ')}</small></span>
        <State channel={task}/></button>)}
      {!tasks.length&&!service.status?.services.length&&<p className="dev-muted">暂无运行中的服务或任务。</p>}
    </div>}
    {current&&visible?.id===current.id&&<>
      {visible.worker&&<Control row={visible} dirty={props.dirty} service={service} openRun={props.openRun}/>}
      <div className="dev-line dev-status">
        <State channel={visible}/>
        {visible.pid&&<small title={(visible.terminalLabel??'PowerShell')+' 进程号'}>{jobs?(visible.terminalLabel??'PowerShell')+' ':''}PID {visible.pid}</small>}
        {visible.startedAt&&<small>{clock(visible.startedAt)}</small>}
        <div className="spacer"/>
        <IconButton label="复制输出" size={14} icon={Copy} disabled={!lines.length} onClick={()=>void copyText(lines.map(l=>l.text).join(''))}/>
        {jobs&&<>
          {!visible.background&&<button className="mod-button" onClick={()=>showTerminal(visible.id)}>回到终端</button>}
          {online(visible)&&<button className="mod-button" disabled={busy||visible.state==='stopping'} onClick={()=>void send({action:'interrupt',...commandRef(visible)})}><Square size={14}/>停止</button>}
          {visible.background&&<button className="mod-button" disabled={busy||visible.state==='stopping'} onClick={()=>void send({action:'restart',...commandRef(visible)})}><RotateCcw size={14}/>重启</button>}
          {!online(visible)&&<IconButton label={visible.background?'移除进程记录':'结束终端及其子进程'} icon={X} size={15}
            onClick={()=>confirm(visible)}/>}
        </>}
      </div>
      <ProcessList key={'children:'+visible.id} project={project} row={visible} jobs={jobs} browse={browse} service={service}/>
      {!jobs&&service.status?.error&&<p className="dev-error" role="alert">{service.status.error}</p>}
      <Output key={'output:'+current.id} channel={current} lines={lines}/>
      {!jobs&&(!visible.worker||visible.control==='operator'&&visible.pid)&&
        <Input key={'prompt:'+visible.id} service={service} row={visible} onJob={showJobs} buffers={buffers.current}/>}
    </>}
    {closing&&<Dialog label={closing.worker?'移除终端记录':closing.background?'移除进程记录':'结束终端'} dismiss={()=>confirm(undefined)} className="dev-dialog">
      <p>{closing.background||closing.worker?'移除本页中已结束的终端和输出。':'将结束 '+closing.name+' 和它启动的子进程，并清除该会话的变量与历史。'}</p>
      <footer><button className="mod-button" onClick={()=>confirm(undefined)}>取消</button>
        <button className="mod-button primary" onClick={()=>void close()}>确认{closing.background||closing.worker?'移除':'结束'}</button></footer>
    </Dialog>}
    {starting&&<StartDialog terminals={personal} service={service} dismiss={()=>start(false)}
      created={id=>{choose(id);start(false)}}/>}
  </section>
}

function StartDialog({terminals,service,dismiss,created}:{terminals:Channel[];service:Service;dismiss:()=>void;created:(id:string)=>void}){
  const [chosen,select]=useState(terminals[0].id)
  const [cmd,type]=useState('')
  const [name,rename]=useState('')
  const source=terminals.find(t=>t.id===chosen)
  return <Dialog label="启动后台进程" dismiss={dismiss} className="dev-dialog">
    <form onSubmit={async e=>{
      e.preventDefault()
      if(!source||!cmd.trim())return
      const result=await service.send({action:'background',id:source.id,name:name.trim()||title(cmd),command:cmd})
      if(result)created(result.id)
    }}>
      <label>名称（可选）<input value={name} maxLength={96} placeholder="开发服务器" onChange={e=>rename(e.target.value)}/></label>
      <label>{source?.terminalLabel??'PowerShell'} 命令<textarea autoComplete="off" rows={3} spellCheck={false} placeholder="npm run dev" required
        value={cmd} onChange={e=>type(e.target.value)}/></label>
      <label>继承终端<select value={chosen} onChange={e=>select(e.target.value)}>
        {terminals.map(t=><option key={t.id} value={t.id}>{t.name} · {t.cwd}</option>)}</select></label>
      {service.error&&<p role="alert">{service.error}</p>}
      <footer><button type="button" className="mod-button" onClick={dismiss}>取消</button>
        <button className="mod-button primary" disabled={service.busy||!source||!cmd.trim()}><Play size={14}/>启动</button></footer>
    </form>
  </Dialog>
}
