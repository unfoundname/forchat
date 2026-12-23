import {repositoryPath} from './records/repositoryPaths'
import type {WorkerSpace} from './development/workspace'
import type {ElementReference} from '../files/elementProbe'
import {useEffect,useState} from 'react'
import {FileViewer} from '../files/FileViewer'
import {fileItem,visibleName,type FileItem} from '../files/files'
import {ApiError,errorText,request} from './api'
import {resourceBlob} from './delivery/resource'
import type {HostFile,HostProject} from './types'

function permitted(file:HostFile,project:HostProject,space?:WorkerSpace) {
  const [kind,id,operation]=file.url.slice(1).split('/')
  if(kind==='sessions')return operation==='attachments'&&project.sessions.some(s=>s.id===id)
  const snapshot=!!file.runId&&/^[a-zA-Z0-9_-]+$/.test(file.runId)&&
    file.url.startsWith('/projects/'+project.id+'/versions/'+file.runId+'/source-file?path=')
  if(kind==='projects'&&id===project.id&&(snapshot||file.url.startsWith(repositoryPath(project.id,[],space)+'-file?path='))) {
    const params=new URLSearchParams(file.url.split('?')[1])
    const parts=params.get('path')?.split('/')
    return (snapshot||project.sourceBound)&&params.size===1&&!!parts?.length&&parts.every(p=>!!p&&p!=='.'&&p!=='..'&&!/[\\\x00-\x1f]/.test(p))
  }
  if(kind==='projects')return id===project.id&&/^\/projects\/[^/]+\/versions\/[^/]+\/artifacts\/\d+$/.test(file.url)
  return kind==='runs'&&['artifacts','delivery-files'].includes(operation)&&project.runs.some(r=>r.id===id)
}

export function HostFileView({source,project,space,initialWeb,active,expanded,expand,close,quote,edit}:{
  space?:WorkerSpace;initialWeb?:boolean
  edit?:(path:string,line?:number)=>void
  source:HostFile;project:HostProject;active:boolean;expanded:boolean;expand:(v:boolean)=>void;close:()=>void;quote:(text:string,element?:ElementReference)=>void
}) {
  const [result,setResult]=useState<{file:FileItem;blob:File}>()
  const [error,warn]=useState('')
  const [attempt,retry]=useState(0)
  useEffect(()=>{
    if(!active||result)return
    const controller=new AbortController()
    const signal=controller.signal
    warn('')
    async function load() {
      if(!source.blob&&!permitted(source,project,space))throw Error('这个文件不属于当前项目或来源已失效。')
      const name=visibleName(source.title)
      const blob=source.blob??await resourceBlob({...source,name,path:source.url},await request(source.url,{signal}))
      if(signal.aborted)return
      const data=new File([blob],name,{type:blob.type})
      const file=fileItem(data,{id:source.id,origin:source.url.startsWith('/runs/')?'worker':'user'})
      setResult({file,blob:data})
    }
    void load().catch(e=>{if(!signal.aborted)warn(e instanceof ApiError&&e.status===409?'文件版本已变化，请在交付记录更新后重新打开。':errorText(e))})
    return ()=>controller.abort()
  },[source,active,attempt,result])
  if(!result)return <div className="fc-empty" role={error?'alert':'status'}>{error||'正在读取文件…'}
    {error&&<button className="mod-button" onClick={()=>retry(n=>n+1)}>重新读取</button>}</div>
  // HTML starts in source view. StaticPage renders only the inert, allow-listed copy.
  const path=source.url.startsWith(repositoryPath(project.id,[],space)+'-file?')?new URL(source.url,location.origin).searchParams.get('path'):undefined
  return <FileViewer initialWeb={initialWeb} file={result.file} blob={result.blob} sourceLabel="文件预览" reveal={source.reveal}
    edit={edit&&path?()=>edit(path,source.reveal?.position?.line):undefined}
    close={close} active={active} expanded={expanded} onExpandedChange={expand}
    onQuote={(value,anchor)=>{
      const name=(path||result.file.name).slice(0,510)
      if(anchor?.element)quote(anchor.element.label||anchor.element.tag,{...anchor.element,source:'HTML 文件 · '+name})
      else quote(result.file.name+' / '+value)
    }}/>
}
