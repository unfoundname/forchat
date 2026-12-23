import {useState} from 'react'
import {ExternalLink,Globe2} from 'lucide-react'
import type {DeliveryProps} from '../types'
import {workspaceURL,type WorkerSpace} from '../development/workspace'
import {useRecordSync} from '../records/useRecordSync'
import {repositoryFile} from '../records/repositoryPaths'
import {HostFileView} from '../HostFileView'
import {BrowserDocument} from './BrowserDocument'
import {Menu} from '../../shared/ui'

type Props=Pick<DeliveryProps,'project'|'active'|'feedback'>&{
  space:WorkerSpace;initial?:string;edit:(path:string)=>void;expand:(value:boolean)=>void;expanded:boolean
  close:()=>void;processes:()=>void;files:()=>void
}
type Entry={urls:string[];listeners?:string[];file?:string;revision?:string}

export function WorkerBrowser({project,active,space,feedback,initial,edit,expanded,expand,close,processes,files}:Props){
  const [choice,select]=useState(initial)
  const state=useRecordSync({path:workspaceURL(project.id,space)+'preview',active,
    parse:value=>value as Entry,waitMs:3000})
  const links=state.value?.urls??[]
  const selected=choice&&state.value?.listeners?.find(link=>new URL(link).host===new URL(choice).host)
  const url=selected||links[0]
  if(state.error)return <p className="dev-error" role="alert">{state.error}</p>
  if(url)return <BrowserDocument key={url} url={url} title={space.name} frame={!window.forchat?.browser}
    active={active} cite={element=>feedback(space.run,element.label||element.tag,element)}
    tools={links.length>1?<Menu label="切换预览服务" className="mod-button"
      choices={links.map(link=>({label:link,selected:link===url,action:()=>select(link)}))}>
      <ExternalLink size={15}/>{links.length}</Menu>:undefined}/>
  if(state.value?.file){
    const parts=state.value.file.split('/')
    const name=parts.pop()!
    const file=repositoryFile(project.id,parts,{name,kind:'file'},space)
    return <HostFileView key={file.id+state.value.revision} source={file} project={project} space={space}
      initialWeb active={active} expanded={expanded} expand={expand} close={close} edit={edit}
      quote={(text,element)=>feedback(space.run,text,element)}/>
  }
  return <div className="dev-empty" role="status">
    <Globe2 size={24}/>
    <p>{state.loading?'正在查找预览…':'该工作树暂无网页预览'}</p>
    <div className="dev-line"><button className="mod-button" onClick={files}>查看文件</button>
      <button className="mod-button" onClick={processes}>查看进程</button></div>
  </div>
}
