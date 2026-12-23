import {useState} from 'react'
import {ArrowLeft,Layers3,PanelTop} from 'lucide-react'
import type {DeliveryProps} from '../types'
import {useVersions} from '../delivery/useVersions'
import {VersionPreview} from '../delivery/VersionPreview'
import {BrowserBar,BrowserDocument} from './BrowserDocument'

export function ProjectBrowser({project,active,feedback,initial}:Pick<DeliveryProps,'project'|'active'|'feedback'>&{initial?:string}){
  const [url,visit]=useState(initial??'')
  const [version,preview]=useState('')
  const catalog=useVersions(project.id,active&&!url,project.acceptedRunId)
  const accepted=catalog.accepted.filter(v=>v.canPreview)
  const current=accepted.find(v=>v.runId===version)
  const desktop=!!window.forchat?.browser
  if(url)return <BrowserDocument url={url} title="网页" frame={false} active={active} home={()=>visit('')}
    cite={element=>feedback('',element.label||element.tag,element)}/>
  if(version&&current)return <div className="fc-version-browser">
    <button className="mod-button fc-browser-return" onClick={()=>preview('')}><ArrowLeft size={15}/>返回浏览器</button>
    <VersionPreview key={version} item={current} project={project} active={active} visible
      sync={catalog.refresh} feedback={feedback}/>
  </div>
  return <section className="fc-browser-start" aria-label="浏览器">
    {desktop&&<BrowserBar open={visit}/>}
    <div className="fc-start-content" data-scroll>
      {!desktop&&<p>普通网址可在 ForChat 桌面端打开。</p>}
      <h3><Layers3 size={16}/>项目网页</h3>
      {accepted.map(v=><button className="fc-browser-row" key={v.runId} aria-label={'预览 V'+v.versionNumber}
        onClick={()=>preview(v.runId)}>
        <PanelTop size={17}/><b>V{v.versionNumber}</b>
        <span className="truncate">{v.summary||v.title}</span><small>{v.preview?.status==='ready'?'预览中':'预览'}</small>
      </button>)}
      {catalog.error?<p role="alert">{catalog.error}</p>:!accepted.length&&<p role="status">
        {catalog.loading?'正在读取项目版本…':'暂无可预览的已验版本。可从项目文件打开 HTML。'}</p>}
    </div>
  </section>
}
