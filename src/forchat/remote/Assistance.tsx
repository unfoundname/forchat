import {useState,type FormEvent} from 'react'
import {AppWindow,Check,Copy,Eye,EyeOff,Monitor,MonitorUp,MousePointer2,ShieldCheck} from 'lucide-react'
import {Dialog,IconButton} from '../../shared/ui'
import {timestamp,type Desktop,type ProcessInfo,type Receiver,type Submit} from './useRemote'
import {Interfaces,LanCode,useInterfaces,type Invitation} from './LocalNetwork'

type Control={busy:string;submit:Submit}
const consentName=(mode?:string)=>mode==='control'?'查看屏幕并操作鼠标键盘':'仅查看屏幕'
const phase={available:'等待桌面请求',idle:'准备请求',pending:'等待对方确认',approved:'对方已同意',
  window:'已打开系统窗口',expired:'邀请已过期',declined:'对方已拒绝',ended:'协助已结束',failed:'协助中断'}
const live=(desktop?:Desktop)=>desktop&&['pending','approved','window'].includes(desktop.status)

export function DesktopControl({desktop,busy,submit,canAsk}:Control&{desktop?:Desktop;canAsk:boolean}){
  const ask=(mode:string)=>submit('desktop',{operation:'request',mode})
  const act=(operation:string)=>submit('desktop',{operation,invitation:desktop?.invitation})
  return <section aria-label="桌面协助">
    <h3><MonitorUp size={17}/>桌面协助</h3>
    {desktop&&live(desktop)?<>
      <p role="status">{phase[desktop.status]} · {consentName(desktop.mode)}</p>
      {desktop.status==='window'&&<p>连接结果以 Windows 远程桌面窗口为准。</p>}
      <div className="fr-actions">
        {desktop.status==='approved'&&<button className="mod-button primary" disabled={!!busy} onClick={()=>act('open')}>
          <AppWindow size={15}/>打开对方桌面</button>}
        <button className="mod-button" disabled={!!busy} onClick={()=>act('end')}>
          {desktop.status==='pending'?'取消请求':'结束协助'}</button>
      </div>
    </>:<>
      {desktop&&<p role="status">{desktop.error||phase[desktop.status]}</p>}
      {canAsk?<><p>对方同意后，通过 Windows 远程桌面查看当前会话。需要系统允许会话共享。</p>
        <div className="fr-actions">
          <button className="mod-button" disabled={!!busy} onClick={()=>ask('view')}><Eye size={15}/>请求查看</button>
          <button className="mod-button" disabled={!!busy} onClick={()=>ask('control')}><MousePointer2 size={15}/>请求操作</button>
        </div></>:<p>请对方在「本机接收」开启桌面协助，然后重新连接。</p>}
    </>}
  </section>
}

function Incoming({desktop,busy,submit}:Control&{desktop:Desktop}){
  const decide=(decision:string)=>submit('decision',{decision,invitation:desktop.invitation})
  const pending=desktop.status==='pending'
  return <section className={live(desktop)?'fr-incoming':''} aria-live="polite">
    <h3><Monitor size={17}/>{pending?'收到桌面请求':'桌面协助'}</h3>
    {live(desktop)?<>
      <p><strong>{desktop.device}</strong> · {consentName(desktop.mode)}</p>
      {pending?<p>请先核对对方身份。请求在 90 秒后失效。</p>:
        <p>{desktop.status==='approved'?'已同意，等待对方打开桌面。':'对方已申请打开系统窗口。可在 Windows 中确认或拒绝连接。'}</p>}
      <div className="fr-actions">
        {pending&&<button className="mod-button primary" disabled={!!busy} onClick={()=>decide('allow')}>同意{consentName(desktop.mode)}</button>}
        <button className="mod-button" disabled={!!busy} onClick={()=>decide(pending?'decline':'end')}>{pending?'拒绝':'结束协助'}</button>
      </div>
    </>:<p>{desktop.status==='available'?'等待对方请求查看或操作屏幕。每次连接都需要你确认。':'上次请求已结束，仍可接收新请求。'}</p>}
  </section>
}

const statusLabel={running:'运行中',stopped:'已停止',unhealthy:'检查异常',starting:'启动中',failed:'已退出'}
export function ProcessSummary({info}:{info:ProcessInfo}){
  return <>
    <div className="fr-meta">
      <span className="fr-status" data-tone={info.status==='running'?'good':info.status==='stopped'?'':'warn'}>{statusLabel[info.status]}</span>
      {info.pid&&<span>PID {info.pid}</span>}
      {info.startedAt&&<span>启动于 {timestamp(info.startedAt)}</span>}
    </div>
    {info.error&&<p role="alert">{info.error}</p>}
    {info.log&&<pre tabIndex={0} aria-label="最近运行日志" data-scroll>{info.log}</pre>}
  </>
}

function Authorization({code}:{code:string}) {
  const [visible,show]=useState(false)
  const [result,note]=useState('')
  async function copy(){
    try{await navigator.clipboard.writeText(code);note('已复制，请通过可信渠道交给对方。')}
    catch{note('无法访问剪贴板，请显示后手动复制。')}
  }
  return <section>
    <h3>本次授权码</h3>
    <div className="fr-file">
      <input readOnly aria-label="本次授权码" autoComplete="off" value={code} type={visible?'text':'password'} onFocus={e=>e.target.select()}/>
      <IconButton icon={visible?EyeOff:Eye} label={visible?'隐藏授权码':'显示授权码'} onClick={()=>show(!visible)}/>
      <IconButton icon={result.startsWith('已复制')?Check:Copy} label="复制授权码" onClick={copy}/>
    </div>
    <p role="status">{result||'仅本次显示。请只交给可信任的项目负责人。'}</p>
  </section>
}

type ReceiveProps=Control&{path:string;receiver?:Receiver;code:string;remember:(v?:Invitation)=>void}
export function Receive({path,receiver,code,remember,submit,busy}:ReceiveProps){
  const [lan,setLan]=useState(receiver?.transport!=='ssh')
  const network=useInterfaces(path,lan&&!receiver)
  const [app,setApp]=useState(false)
  const [desktop,setDesktop]=useState(true)
  const [closing,confirm]=useState(false)
  const [port,setPort]=useState('')
  async function enable(e:FormEvent<HTMLFormElement>){
    e.preventDefault()
    const data=new FormData(e.currentTarget)
    const result=await submit<Invitation>('receive',{desktop,entry:app?String(data.get('entry')).trim():'',
      ...lan?{transport:'lan',interface:network.current?.address}:{},
      port:app?Number(port):0,health:app&&port?String(data.get('health')||'/'):'/'})
    if(result)remember(result)
  }
  async function revoke(){
    if(await submit('revoke')){remember();confirm(false)}
  }
  if(receiver)return <>
    <div className="fr-title"><ShieldCheck size={22}/><h2>本机接收中</h2><span className="fr-status" data-tone="good">已开启</span></div>
    <p>开启于 {timestamp(receiver.since)}{receiver.projectId?' · 已绑定远端项目':' · 等待对方配对'}</p>
    {receiver.desktop&&<Incoming desktop={receiver.desktop} busy={busy} submit={submit}/>}
    {receiver.transport==='lan'?<LanCode receiver={receiver} code={code} remember={remember} busy={busy} submit={submit}/>:
      !receiver.projectId&&(code?<Authorization code={code}/>:<p>已离开过此页，需要新授权码时请关闭后重新开启。</p>)}
    {receiver.entry&&<section>
      <h3><AppWindow size={17}/>应用接收 {receiver.current?.version}</h3>
      <p>{receiver.entry}{receiver.port?' · 127.0.0.1:'+receiver.port+receiver.health:' · 桌面进程'}</p>
      {receiver.busy?<p>正在处理远程操作…</p>:receiver.process&&<ProcessSummary info={receiver.process}/>}
    </section>}
    <div className="fr-actions"><button className="mod-button" disabled={!!busy} onClick={()=>confirm(true)}>关闭接收</button></div>
    {closing&&<Dialog label="关闭本机接收" dismiss={()=>confirm(false)} className="fr-dialog">
      <p>本次授权码将失效，桌面协助和本机托管的应用都会停止。保留已部署版本。</p>
      <div className="fr-actions fr-footer">
        <button className="mod-button" onClick={()=>confirm(false)}>取消</button>
        <button className="mod-button primary" disabled={!!busy} onClick={revoke}>确认关闭</button>
      </div>
    </Dialog>}
  </>
  return <form onSubmit={enable} className="fr-receive">
    <div className="fr-title"><Monitor size={22}/><h2>允许另一台电脑连接</h2></div>
    <p>{lan?'在同一局域网内，通过一次性配对码连接。':'对方通过已有的 SSH 账号连接本机。'}</p>
    <fieldset disabled={!!busy}>
      <div className="fr-stack">
        <div className="switcher" aria-label="连接方式">
          <button type="button" aria-pressed={lan} onClick={()=>setLan(true)}>局域网</button>
          <button type="button" aria-pressed={!lan} onClick={()=>setLan(false)}>SSH</button>
        </div>
        {lan&&<><Interfaces value={network}/><p>开启后，同一网段内可发现本机名称和连接地址。请只在可信网络开启。</p></>}
      </div>
      <label className="fr-choice">
        <input type="checkbox" checked={desktop} onChange={e=>setDesktop(e.target.checked)}/>
        <span><strong>桌面协助</strong><small>对方可以申请查看或操作当前 Windows 桌面，每次都由你确认。</small></span>
      </label>
      <label className="fr-choice">
        <input type="checkbox" checked={app} onChange={e=>setApp(e.target.checked)}/>
        <span><strong>部署并运行应用</strong><small>授权对方上传 ZIP，在本机以当前账号执行指定入口。仅向可信任的人开放。</small></span>
      </label>
      {app&&<div className="fr-stack">
        <label>包内启动文件<input name="entry" placeholder="例如 app.exe、server.js 或 main.py" required/></label>
        <div className="fr-pair">
          <label>HTTP 端口<input type="number" placeholder="桌面应用留空" min="1" max="65535" value={port} onChange={e=>setPort(e.target.value)}/></label>
          {port&&<label>健康检查路径<input name="health" defaultValue="/"/></label>}
        </div>
      </div>}
      <button className="mod-button primary" disabled={!app&&!desktop||!!busy||lan&&!network.current}>
        {busy?'正在开启…':lan?'开启接收并生成配对码':'开启接收并生成授权码'}</button>
    </fieldset>
  </form>
}
