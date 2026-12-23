import {useEffect,useRef,useState} from 'react'
import {Check,ChevronsUpDown,Copy,Monitor,Network} from 'lucide-react'
import {IconButton} from '../../shared/ui'
import {errorText,get,post} from '../api'
import {useAutoRefresh} from '../useAutoRefresh'
import type {Receiver,Submit,Target} from './useRemote'

type Adapter={name:string;address:string;prefix:number}
type Device={name:string;host:string;port:number}
type Nearby={devices:Device[];warning?:string}
type Result<T>={key:string;data?:T;error?:string}

function useVisibleResource<T>(key:string,fetcher:(signal:AbortSignal)=>Promise<T>,interval:number) {
  const [result,update]=useState<Result<T>>()
  const pending=useRef<AbortController|null>(null)
  async function read(){
    if(!key||pending.current||document.hidden)return
    const controller=new AbortController()
    pending.current=controller
    try{
      const data=await fetcher(controller.signal)
      if(!controller.signal.aborted)update({key,data})
    }catch(error){
      if(!controller.signal.aborted)update({key,error:errorText(error)})
    }finally{if(pending.current===controller)pending.current=null}
  }
  useEffect(()=>{
    void read()
    return ()=>{pending.current?.abort();pending.current=null}
  },[key])
  useAutoRefresh(read,interval,!!key,key)
  return result?.key===key?result:undefined
}

export function useInterfaces(path:string,enabled:boolean,initial?:string){
  const [selected,choose]=useState(initial)
  const result=useVisibleResource(enabled?path:'',async signal=>
    (await get<{interfaces:Adapter[]}>(path+'/networks',signal)).interfaces,15000)
  const items=result?.data??[]
  const current=items.find(a=>a.address===selected)??(items.length===1||!selected?items[0]:undefined)
  return {items,choose,current,error:result?.error,loading:!result}
}

export function Interfaces({value}:{value:ReturnType<typeof useInterfaces>}) {
  const {items,choose,current,loading,error}=value
  if(!items.length)return <p role="status">{error||(loading?'正在读取本机网卡…':'没有可用的内网 IPv4 地址。请连接 Wi-Fi 或有线网络。')}</p>
  const index=current?.address
  return <div className="fr-network">
    <Network size={15}/>
    {items.length===1?<span>{items[0].name} · {items[0].address}</span>:<>
      <select aria-label="选择本机网卡" value={index??''} onChange={e=>choose(e.target.value)}>
        {!current&&<option value="" disabled>请重新选择本机网卡</option>}
        {items.map(a=><option value={a.address} key={a.address}>{a.name} · {a.address}</option>)}
      </select><ChevronsUpDown size={14}/>
    </>}
    <input type="hidden" name="interface" value={index??''}/>
  </div>
}

type LanTarget=Extract<Target,{transport:'lan'}>
export function LanFields({path,target,paired,network}:{path:string;target?:LanTarget;paired:boolean;
  network:ReturnType<typeof useInterfaces>}) {
  const address=network.current?.address
  const [host,setHost]=useState(target?.host??'')
  const [port,setPort]=useState(target?String(target.port):'')
  const keep=!!target&&paired&&address===target.interface&&host===target.host&&String(target.port)===port
  const nearby=useVisibleResource(address&&!keep?path+'/'+address:'',signal=>
    post<Nearby>(path+'/discover',{interface:address},signal),5500)
  const devices=nearby?.data?.devices??[]
  const message=nearby?.error||nearby?.data?.warning
  const pin=useRef<HTMLInputElement>(null)
  return <div className="fr-stack">
    <Interfaces value={network}/>
    {address&&!keep&&<div className="fr-nearby">
      <strong>附近的 ForChat</strong>
      {!devices.length?<p role="status">{message||(!nearby?'正在查找已开启接收的电脑…':'暂未发现设备。可直接填写对方显示的地址和端口。')}</p>:
        devices.map(d=>{
          const selected=d.host===host&&String(d.port)===port
          return <button type="button" className="fr-device" key={d.host+':'+d.port} aria-pressed={selected}
            onClick={()=>{setHost(d.host);setPort(String(d.port));pin.current?.focus()}}>
            <Monitor size={17}/><span className="truncate">{d.name}</span><small>{d.host}:{d.port}</small>
            {selected&&<Check size={15}/>}
          </button>
        })}
    </div>}
    <div className="fr-address">
      <label>接收端 IP<input name="host" required value={host} spellCheck={false} placeholder="192.168.1.28"
        onChange={e=>setHost(e.target.value.trim())} onPaste={e=>{
          const parts=e.clipboardData.getData('text').trim().match(/^([\d.]+):(\d{1,5})$/)
          if(parts){e.preventDefault();setHost(parts[1]);setPort(parts[2]);pin.current?.focus()}
        }}/></label>
      <label>连接端口<input type="number" name="port" required min="1024" max="65535" value={port}
        onChange={e=>setPort(e.target.value)} placeholder="端口"/></label>
    </div>
    <label>配对码<input name="receiverCode" className="fr-pin-field" ref={pin} inputMode="numeric" autoComplete="off"
      pattern="[0-9]{8}" maxLength={8} required={!keep} placeholder={keep?'留空保留当前配对':'输入对方显示的 8 位数字'}
      onPaste={e=>{
        const value=e.clipboardData.getData('text').replace(/\s/g,'')
        if(/^[0-9]{8}$/.test(value)){e.preventDefault();e.currentTarget.value=value}
      }}/></label>
  </div>
}

export type Invitation={receiver:Receiver;code:string}
export function LanCode({receiver,code,busy,submit,remember}:{receiver:Receiver;code:string;busy:string;
    submit:Submit;remember:(v:Invitation)=>void}){
  const [note,setNote]=useState('')
  const paired=receiver.pairing==='paired'
  const valid=!!code&&receiver.pairing==='waiting'
  const endpoint=receiver.interface+':'+receiver.listenPort
  async function renew(){
    const result=await submit<Invitation>('renew')
    if(result){remember(result);setNote('')}
  }
  async function copy(text:string,label:string){
    try{await navigator.clipboard.writeText(text);setNote(label+'已复制。')}
    catch{setNote('无法访问剪贴板，请手动复制。')}
  }
  return <section className="fr-invitation" aria-label="局域网配对">
    {paired?<h3><Check size={17}/>局域网已配对</h3>:<>
      <h3>配对码</h3>
      {valid?<div className="fr-pin">
        <output aria-label="本次配对码">{code.slice(0,4)} {code.slice(4)}</output>
        <IconButton label="复制配对码" icon={Copy} onClick={()=>copy(code,'配对码')}/>
      </div>:<p>{receiver.pairing==='expired'?'配对码已过期或尝试次数已用尽。':'离开页面后，原配对码不再显示。'}</p>}
      {valid&&receiver.expiresAt&&<p>请在 {new Date(receiver.expiresAt*1000).toLocaleTimeString('zh-CN',{hour12:false})} 前在另一台电脑输入。配对成功后立即失效。</p>}
      {!valid&&<button className="mod-button primary" disabled={!!busy} onClick={renew}>生成新配对码</button>}
    </>}
    <div className="fr-endpoint"><Network size={15}/><span>{endpoint}</span>
      <IconButton label="复制连接地址" icon={Copy} onClick={()=>copy(endpoint,'连接地址')}/></div>
    {!paired&&<p>{receiver.discovery==='manual'?'自动发现不可用，请对方手动填写上方地址。':'若列表中没有这台电脑，可在接收端 IP 栏粘贴上方地址。'}</p>}
    {!!note&&<p role="status">{note}</p>}
  </section>
}
