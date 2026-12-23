import { useListSetting, useReadingPosition } from '../dispatch/listMemory'
import { useMemo, useState } from 'react'
import { ChevronRight, Copy, Download, File, Network, Search, X } from 'lucide-react'
import { menuFor,copyText } from '../shared/context'
import type { Run } from '../data/runs'
import { FileIcon } from '../files/FileList'
import { downloadFile, fileSize, type FileItem } from '../files/files'
import { IconButton, Menu } from '../shared/ui'
import type { Conversation, ConversationStore } from './model'

const types=['全部文件','我的附件','Agent 简报','Worker 产物','最终交付']
function category(file:FileItem) {
  return file.resource==='delivery-files'?4 : file.origin==='user'?1 : file.origin==='agent'?2:3
}

export function SessionFiles({session,store,open,active,follow,track,memory}:{
  session:Conversation; store:ConversationStore; open:(item:FileItem)=>void; active?:string; follow:(file:FileItem)=>void;memory:string
  track:(run:Run,workerId?:string)=>void
}) {
  const [scope,choose]=useListSetting(memory+'/scope',0)
  const [text,search]=useListSetting(memory+'/query','')
  const [expanded,toggle]=useListSetting<Record<string,boolean>>(memory+'/groups',{})
  const [error,showError]=useState('')
  const rows=useMemo(()=>{
    const items=new Map<string,{file:FileItem;title:string;worker?:string;run?:Run}>()
    const runs=new Map(store.records.map(r=>[r.id,r]))
    for(const id of [...session.runIds].reverse()) {
      const run=runs.get(id)
      if (!run)continue
      for(const f of store.filesFor(id)) {
        // An attachment cited by later turns still belongs to its original message.
        if (f.runId && f.runId!==run.id) continue
        items.set(f.id,{file:f,title:run.title,run,worker:run.workers.find(w=>w.id===f.workerId)?.name})
      }
    }
    for (const turn of store.inbox[session.id]??[]) {
      for(const f of turn.attachments??[])if (!items.has(f.id))items.set(f.id,{file:f,title:turn.body})
    }
    return [...items.values()]
  },[session,store.records,store.inbox])
  const terms=text.trim().toLowerCase().split(/\s+/)
  const filtered=rows.filter(({file,title,worker})=>{
    if(scope!==0 && category(file)!==scope)return false
    const index=[file.name,file.path,worker,title,types[category(file)]].join(' ').toLowerCase()
    return terms.every(t=>index.includes(t))
  })
  const groups=new Map<string,typeof filtered>()
  for(const row of filtered) {
    const key=row.run?.id ?? 'local'
    if(!groups.has(key))groups.set(key,[])
    groups.get(key)!.push(row)
  }
  const list=useReadingPosition(memory+'/files/'+scope+'/'+text,filtered.map(r=>r.file.id).join('/'))
  return <section className="conversation-files" aria-label="会话文件列表">
    <div className="cf-tools">
      <label className="mod-search"><Search size={15}/><input aria-label="搜索会话文件" placeholder="文件、需求或 Worker"
        value={text} onChange={e=>search(e.target.value)}/></label>
      {text&&<IconButton icon={X} label="清除文件搜索" size={15} onClick={()=>search('')}/>}
      <Menu label="文件来源" className="mod-button" choices={types.map((name,index)=>({
        label:name,selected:index===scope,action:()=>choose(index),
      }))}>{types[scope]}<small>{filtered.length}</small><ChevronRight size={13}/></Menu>
    </div>
    {error&&<p role="alert" className="attachment-error">{error}</p>}
    <div className="cf-list" ref={list}>
      {[...groups].map(([id,group],i)=><details className="cf-group" key={id+scope+!!text} data-reading-key={id}
        open={expanded[id+scope+!!text]??(i===0||!!text||!!scope)}
        onToggle={e=>{const key=id+scope+!!text,open=e.currentTarget.open
          if(open!==(expanded[key]??(i===0||!!text||!!scope)))toggle(prev=>({...prev,[key]:open}))
        }}>
        <summary><ChevronRight size={14}/><span className="truncate">{group[0].run?.title??'仅保存在本机'}</span>
          <small>{group.length}</small>
        </summary>
      {group.sort((a,b)=>Number(b.file.resource==='delivery-files')-Number(a.file.resource==='delivery-files')).map(({file,worker,run})=>{
        const kind=category(file)
        const context=kind===3?worker:types[kind]
        return <div className="cf-entry" key={file.id} data-active={active===file.id} onContextMenu={e=>menuFor(e,[
          {label:'预览文件',icon:File,action:()=>open(file)},
          {label:'复制文件名',icon:Copy,action:()=>void copyText(file.name)},
          {label:'下载文件',icon:Download,action:()=>void downloadFile(file).catch(()=>showError('本机未找到文件。'))},
          ...(run&&file.workerId?[{label:'定位 Worker',icon:Network,action:()=>track(run,file.workerId)}]:[]),
          ...(file.runId||file.messageId?[{label:'定位来源',icon:ChevronRight,action:()=>follow(file)}]:[]),
        ])}>
          <button className="cf-open" aria-label={'预览 '+file.name} onClick={()=>open(file)}>
            <FileIcon file={file} size={19}/>
            <span className="mod-row-copy"><b className="truncate">{file.name}</b>
              <small className="truncate">{context}　{fileSize(file.size)}{file.localOnly?'　仅预览':''}</small>
            </span>
          </button>
          {run && file.workerId && <IconButton label={'定位 Worker '+file.name} size={15} icon={Network}
            onClick={()=>track(run,file.workerId)}/>}
          <IconButton label={'下载 '+file.name} size={15} icon={Download} onClick={()=>{
            showError('')
            downloadFile(file).catch(()=>showError('本机未找到文件，请检查本地存储。'))
          }}/>
          {(file.runId||file.messageId)&& <IconButton label={'定位来源 '+file.name} icon={ChevronRight}
            onClick={()=>follow(file)} size={15}/>}
        </div>
      })}
      </details>)}
      {!filtered.length&&<div className="mod-empty">{rows.length?'没有匹配的文件':'从下方添加第一份附件'}</div>}
    </div>
  </section>
}

