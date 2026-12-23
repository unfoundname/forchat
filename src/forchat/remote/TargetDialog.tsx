import {useState,type FormEvent} from 'react'
import {FolderOpen,Globe,KeyRound,Network} from 'lucide-react'
import {Dialog,IconButton} from '../../shared/ui'
import {errorText} from '../api'
import type {RemoteState,Submit} from './useRemote'
import {LanFields,useInterfaces} from './LocalNetwork'

type KeyName='identityFile'|'knownHostsFile'
type Props={path:string;state:RemoteState;submit:Submit;busy:string;error:string;close:()=>void}
type Mode='lan'|'ssh'|'web'

function KeyFile({name,label,value}:{name:KeyName;label:string;value:string}) {
  const [file,set]=useState(value)
  const [error,fail]=useState('')
  const pick=window.forchat?.chooseSSHFile
  async function choose(){
    try {
      fail('')
      const result=await pick?.(name)
      if(result)set(result)
    }catch(err){fail(errorText(err))}
  }
  return <div className="fr-field">
    <label htmlFor={'remote-'+name}>{label}</label>
    <div className="fr-file">
      <input id={'remote-'+name} name={name} required value={file} spellCheck={false} onChange={e=>set(e.target.value)}
        placeholder={name==='identityFile'?'~/.ssh/id_ed25519':'~/.ssh/known_hosts'}/>
      {pick&&<IconButton type="button" icon={FolderOpen} label={'选择'+label} onClick={choose}/>}
    </div>
    {error&&<p role="alert">{error}</p>}
  </div>
}

export function TargetDialog({path,state,submit,busy,error,close}:Props){
  const target=state.target
  const initial:Mode=!target||target.transport==='lan'?'lan':target.kind==='application'?'ssh':'web'
  const [mode,switchMode]=useState<Mode>(initial)
  const app=mode!=='web'
  const lan=mode==='lan'
  const direct=target?.transport==='lan'?target:undefined
  const ssh=target?.transport!=='lan'?target:undefined
  const network=useInterfaces(path,lan,direct?.interface)
  const web=target?.kind!=='application'?target:null
  const canKeep=!!state.paired&&target?.kind==='application'&&mode===initial&&(!lan||state.connection?.ok===true)
  async function save(e:FormEvent<HTMLFormElement>){
    e.preventDefault()
    const raw=Object.fromEntries(new FormData(e.currentTarget))
    const settings={...raw,port:Number(raw.port),...app?{kind:'application'}:{},...lan?{transport:'lan'}:{}}
    const ok=await submit('',settings,true)
    if(ok)close()
  }
  return <Dialog label={target?'连接设置':'添加远程目标'} className="fr-dialog" dismiss={()=>{if(!busy)close()}}>
    <form onSubmit={save} autoComplete="off">
      <fieldset disabled={!!busy}>
        <div className="switcher" aria-label="目标类型">
          {([['lan','局域网',Network],['ssh','SSH',KeyRound],['web','静态站点',Globe]] as const).map(([id,label,Icon])=>
            <button type="button" key={id} disabled={!!state.current&&initial!==id} aria-pressed={mode===id} onClick={()=>switchMode(id)}>
              <Icon size={15}/>{label}</button>)}
        </div>
        {lan?<LanFields path={path} target={direct} paired={canKeep} network={network}/>:<>
        <div className="fr-address">
          <label>主机名或 IP<input name="host" required placeholder="电脑名称或 Tailscale IP" defaultValue={ssh?.host}/></label>
          <label>SSH 端口<input name="port" required type="number" min="1" max="65535" defaultValue={ssh?.port??22}/></label>
        </div>
        <label>SSH 用户名<input name="username" required placeholder="对方电脑的登录账号" defaultValue={ssh?.username}/></label>
        <KeyFile name="identityFile" label="本机 SSH 私钥路径" value={ssh?.identityFile??'~/.ssh/id_ed25519'}/>
        <KeyFile name="knownHostsFile" label="主机密钥记录路径" value={ssh?.knownHostsFile??'~/.ssh/known_hosts'}/>
        {app&&<label>接收端授权码<input name="receiverCode" type="password" autoComplete="new-password"
            required={!canKeep} placeholder={canKeep?'留空沿用本次授权':'从对方「本机接收」复制'}/></label>}
        </>}
        {app?<div key="app" className="fr-stack">
          <label>验收版本内的 ZIP 路径（可选）<input name="archivePath" spellCheck={false}
            placeholder="例如 release/app.zip" defaultValue={target?.kind==='application'?target.archivePath:''}/></label>
          <p>留空可直接选择已登记的 ZIP 交付包。重启 ForChat 后需重新配对。</p>
        </div>:<div key="web" className="fr-stack">
          <label>静态文件目录<input name="siteDirectory" required defaultValue={web?.siteDirectory??'dist'}/></label>
          <label>Linux 部署目录<input name="remoteDirectory" required placeholder="/srv/site" defaultValue={web?.remoteDirectory}/></label>
          <label>首页检查地址<input name="healthUrl" type="url" required placeholder="https://example.com/" defaultValue={web?.healthUrl}/></label>
        </div>}
      </fieldset>
      {error&&<p role="alert">{error}</p>}
      <div className="fr-actions fr-footer">
        <button type="button" className="mod-button" disabled={!!busy} onClick={close}>取消</button>
        <button className="mod-button primary" disabled={!!busy||lan&&!network.current}>{busy?'正在连接…':lan&&!canKeep?'配对并连接':'保存并连接'}</button>
      </div>
    </form>
  </Dialog>
}
