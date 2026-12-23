import {useEffect,useState} from 'react'
import {ArrowUp,Check,ChevronLeft,ChevronRight,Copy,File,Image,Search,X} from 'lucide-react'
import {copyText,menuFor} from '../../shared/context'
import {IconButton} from '../../shared/ui'
import {visibleName} from '../../files/files'
import {DisclosureMark} from '../Disclosure'
import type {DeliveryProps,Raw} from '../types'
import {request,errorText} from '../api'
import {useRunAttachments} from './useVersions'
import {records,string,strings} from './versions'
import {attachmentResource,deliveryFiles,resourceBlob,resourceFile,type Resource} from './resource'
import {ResourceRow} from './ResourceRow'

type Props=Pick<DeliveryProps,'openFile'|'active'>&{runId:string}
type ReadyFile={resource:Resource;authors:string}
type RecordOnly={path:string;authors:string}
const displayName=(name:string)=>name.replace(/^evidence-[a-f0-9]{20}-/i,'')
const summary=(item:ReadyFile)=>[item.authors,!item.resource.sha256?'未提供摘要':''].filter(Boolean).join(' · ')

function ImagePreview({item,active,openFile}:{item:ReadyFile}&Pick<Props,'active'|'openFile'>){
  const {resource}=item
  const [preview,setPreview]=useState<{url:string;blob:Blob}>()
  const [error,warn]=useState('')
  useEffect(()=>{
    if(!active)return
    const controller=new AbortController()
    const {signal}=controller
    let url=''
    async function load(){
      warn('')
      const response=await request(resource.url,{signal,redirect:'error',cache:'no-store'})
      const blob=await resourceBlob(resource,response)
      if(signal.aborted)return
      url=URL.createObjectURL(blob)
      setPreview({url,blob})
    }
    void load().catch(reason=>{if(!signal.aborted)warn(errorText(reason))})
    return ()=>{controller.abort();if(url)URL.revokeObjectURL(url);setPreview(undefined)}
  },[active,resource.url,resource.sha256])
  return <button className="fd-picture" type="button" aria-label={'放大查看 '+displayName(resource.name)}
    onClick={()=>openFile({...resourceFile(resource),blob:preview?.blob})}>
    {preview&&!error?<img alt={displayName(resource.name)} src={preview.url} onError={()=>warn('无法显示图片')}/>:
      <span><Image size={21}/>{error||'读取图片中…'}</span>}
  </button>
}

function Gallery({items,active,openFile}:{items:ReadyFile[]}&Pick<Props,'active'|'openFile'>){
  const [selected,choose]=useState('')
  if(!items.length)return null
  const index=Math.max(0,items.findIndex(row=>row.resource.url===selected))
  const selectedItem=items[index]
  const current=selectedItem.resource
  const step=(delta:number)=>choose(items[(index+delta+items.length)%items.length].resource.url)
  return <div className="fd-gallery" role="group" aria-label="截图证据">
    <ImagePreview item={selectedItem} key={current.url} active={active} openFile={openFile}/>
    <div className="fd-image-caption">
      <ResourceRow item={current} displayName={displayName(current.name)} caption={summary(selectedItem)} openFile={openFile}/>
      {items.length>1&&<div className="fd-paging">
        <IconButton icon={ChevronLeft} label="上一张截图" size={15} onClick={()=>step(-1)}/>
        <small aria-live="polite">{index+1} / {items.length}</small>
        <IconButton icon={ChevronRight} label="下一张截图" size={15} onClick={()=>step(1)}/>
      </div>}
    </div>
  </div>
}

function PathRecord({row}:{row:RecordOnly}) {
  const [copied,mark]=useState(false)
  const name=visibleName(row.path)
  const copy=async()=>mark(await copyText(row.path))
  return <div className="fd-reference" onContextMenu={event=>menuFor(event,[{icon:Copy,label:'复制路径',action:copy}])}>
    <File size={16}/>
    <div><details><summary title={row.path}><span className="truncate">{name}</span></summary>
      <span className="fd-dir">{row.path}</span></details>
      <small>{row.authors}</small></div>
    <IconButton icon={copied?Check:Copy} label={'复制路径 '+name} size={14} onClick={copy} onBlur={()=>mark(false)}/>
  </div>
}

const batch=20
export function DeliveryFiles({delivery,runId,openFile,active,returnToSummary}:Props&{delivery?:Raw;returnToSummary:()=>void}) {
  const [section,select]=useState<'files'|'paths'>('files')
  const [search,filter]=useState('')
  const [limit,show]=useState(batch)
  const {report,files}=deliveryFiles(runId,delivery??{})
  const available:ReadyFile[]=report?[{resource:report,authors:'运行报告'}]:[]
  const references:RecordOnly[]=[]
  for(const {item,resource} of files){
    const authors=strings(item.workers).join('、')
    if(resource)available.push({resource,authors})
    else references.push({path:string(item.path)||string(item.location)||'未命名文件',authors})
  }
  const query=search.trim().toLowerCase()
  const matches=(path:string,worker:string)=>(path+' '+worker).toLowerCase().includes(query)
  const ready=available.filter(row=>matches(row.resource.path,row.authors))
  const paths=references.filter(row=>matches(row.path,row.authors))
  const current=references.length&&(!available.length||section==='paths')?'paths':'files'
  const shots=ready.filter(row=>!query&&row.resource.sha256&&/\.(png|jpe?g|webp)$/i.test(row.resource.name))
  const other=ready.filter(row=>!shots.includes(row))
  const rows=current==='files'?other:paths
  const count=available.length+references.length
  return <aside className="fd-files" aria-label="交付产物" tabIndex={-1}>
    {!!delivery&&<>
      <div className="fd-heading"><h3>交付文件 <small>{count}</small></h3>
        <IconButton className="fd-jump" icon={ArrowUp} label="回到交付结论" onClick={returnToSummary}/></div>
      {count>0?<><label className="fd-search" data-no-context>
        <Search size={15}/><input type="search" aria-label="搜索交付文件" placeholder="搜索文件、路径或 Worker"
          value={search} onChange={e=>{filter(e.target.value);show(batch)}}/>
        {search&&<IconButton icon={X} label="清空搜索" size={14} onClick={()=>{filter('');show(batch)}}/>}
      </label>
      {!!references.length&&<div className="fd-subnav" role="group" aria-label="文件范围">
        <button aria-pressed={current==='files'} disabled={!available.length}
          onClick={()=>{select('files');show(batch)}}>可查看 <span>{ready.length}</span></button>
        <button aria-pressed={current==='paths'}
          onClick={()=>{select('paths');show(batch)}}>路径记录 <span>{paths.length}</span></button>
      </div>}
      <div hidden={current!=='files'}>
        <Gallery items={shots} active={active&&current==='files'} openFile={openFile}/>
        {other.slice(0,limit).map((row,i)=><ResourceRow key={row.resource.url+i} item={row.resource}
          displayName={displayName(row.resource.name)} caption={summary(row)} openFile={openFile}/>)}
        {!ready.length&&<p className="fd-hint">没有匹配的可查看文件。</p>}
      </div>
      <div hidden={current!=='paths'}>
        <p className="fd-hint">{paths.length?'这些路径没有交付下载入口，可复制路径核对来源。':'没有匹配的路径。'}</p>
        {paths.slice(0,limit).map((row,i)=><PathRecord row={row} key={row.path+row.authors+i}/>)}
      </div>
      {limit<rows.length&&<button className="fd-inline fd-expand" onClick={()=>show(limit+batch)}>
        <DisclosureMark/>再显示 {Math.min(batch,rows.length-limit)} 条
      </button>}
      </>:<p className="fd-hint">本轮暂无可查看的交付文件。</p>}
    </>}
    <Attachments runId={runId} openFile={openFile} active={active}/>
  </aside>
}

function Attachments({runId,openFile,active}:Props) {
  const [open,setOpen]=useState(false)
  const result=useRunAttachments(runId,active&&open)
  return <section className="fd-attachments">
    <button className="fd-inline" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <DisclosureMark/>运行附件 {result.data&&<small>{result.data.length}</small>}
    </button>
    {open&&(result.loading?<p className="fd-hint" role="status">正在查找附件…</p>:
      result.error?<p role="alert">{result.error} <button onClick={result.refresh}>重试读取附件</button></p>:
      result.data?.length?records(result.data).map((item,i)=>{
        const file=attachmentResource(runId,string(item.name),typeof item.size==='number'?item.size:undefined)
        return file?<ResourceRow key={file.url} item={file} openFile={openFile}/>:<p key={i}>此附件路径不可用</p>
      }):<p className="fd-hint">没有运行附件。</p>)}
  </section>
}
