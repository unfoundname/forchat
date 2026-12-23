import {useEffect,useRef,useState} from 'react'
import {CircleStop,MessageSquare,Play} from 'lucide-react'
import {errorText,post,segment} from '../api'
import {BrowserDocument} from '../browser/BrowserDocument'
import type {DeliveryProps,Raw} from '../types'
import {useAutoRefresh} from '../useAutoRefresh'
import {readVersions,string,type AcceptedVersion} from './versions'

function isolatedAddress(value:unknown) {
  if(typeof value!=='string')return
  try{
    const target=new URL(value)
    if(target.protocol==='http:'&&target.hostname==='127.0.0.1'&&target.port&&
       !target.username&&!target.password&&location.origin!==target.origin)return target.href
  }catch{/* No navigation on malformed preview data. */}
}

type Props=Pick<DeliveryProps,'project'|'feedback'|'active'>&{
  item:AcceptedVersion;visible:boolean;sync:()=>void
}

export function VersionPreview({item,project,feedback,visible,active,sync}:Props) {
  const [reply,setReply]=useState<Raw>()
  const [problem,report]=useState('')
  const [busy,setBusy]=useState(false)
  const opened=useRef(false)
  const inFlight=useRef(false)
  const last=useRef(item.preview)
  const evidence=reply??item.preview
  const status=string(evidence?.status)
  const url=isolatedAddress(evidence?.url)
  const running=status==='starting'||status==='ready'
  const error=problem||string(evidence?.error)||
    (status==='ready'&&!url?'服务没有提供独立的本机预览地址。':'')
  async function control(action:'start'|'stop'){
    if(inFlight.current)return
    inFlight.current=true
    setBusy(true)
    report('')
    try {
      const response=await post('/projects/'+segment(project.id)+'/previews',{commit:item.runId,action})
      const current=readVersions(response).accepted.find(v=>v.runId===item.runId)
      if(!current?.preview||current.snapshotSha256!==item.snapshotSha256)throw Error('项目版本发生变化，请核对后再预览。')
      setReply(current.preview)
      sync()
    } catch(e){report(errorText(e))}
    finally{inFlight.current=false;setBusy(false)}
  }
  useEffect(()=>{
    if(last.current!==item.preview){last.current=item.preview;setReply(undefined)}
  },[item.preview])
  useEffect(()=>{
    if(visible&&active&&!opened.current){
      opened.current=true
      if(status==='stopped')void control('start')
    }
  },[visible,active,status])
  useAutoRefresh(sync,2000,active&&visible&&status==='starting',item.runId)
  if(!opened.current&&!visible)return null
  const title='已验版本 V'+item.versionNumber
  const tools=<>
    <button className="fd-action" aria-label="提出修改" title="提出修改" onClick={()=>feedback(item.runId,'V'+item.versionNumber+' 网页预览')}>
      <MessageSquare size={15}/><span>提出修改</span></button>
    <button className="fd-action" aria-label={running?'停止预览':'启动预览'} title={running?'停止预览':'启动预览'}
      disabled={busy} onClick={()=>void control(running?'stop':'start')}>
      {running?<CircleStop size={15}/>:<Play size={15}/>}<span>{running?'停止预览':'启动预览'}</span></button>
  </>
  if(status==='ready'&&url)return <div className="fd-preview" hidden={!visible}>
    <BrowserDocument key={url} url={url} frame={evidence?.inspectable===true||!window.forchat?.browser}
      title={title} source={title+' · '+item.snapshotSha256.slice(0,12)} active={active&&visible} tools={tools}
      cite={element=>feedback(item.runId,element.label||element.tag,element)}/>
    {problem&&<p className="fd-hint" role="alert">{problem}</p>}
  </div>
  return <div className="fd-preview" hidden={!visible}>
    <div className="fd-toolbar">
      <span className="truncate">V{item.versionNumber} · {status==='ready'&&url?'预览中':busy||status==='starting'?'正在启动':'已停止'}</span>
      <span className="spacer"/>
      {tools}
    </div>
    {error&&<p className="fd-hint" role="alert">{error}</p>}

  </div>
}
