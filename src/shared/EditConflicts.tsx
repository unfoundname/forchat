import {useSyncExternalStore} from 'react'
import {ChevronRight, Columns2, Copy, HardDrive, RotateCw, X} from 'lucide-react'
import {copyText,menuFor} from './context'
import {panelRegistry,type PanelId} from '../workspace/layoutModel'
import type {Conversation} from '../session/model'
import {chooseCopy,readActive,readConflicts,retrySave,revealConflict,subscribeConflicts,type Conflict} from './editCopies'
import './editConflicts.css'

function textOf(key:string,raw:string,against?:string):string {
  const value=JSON.parse(raw)
  if(!value)return ''
  if(typeof value==='string')return value
  if(key.startsWith('attachments.'))return value.map((file:{name:string})=>file.name).join('、')
  if(key.startsWith('layouts.')){
    const layout=value.current.value
    return [value.current.name,...layout.columns.map((column:PanelId[],index:number)=>{
      const total=column.reduce((sum,id)=>sum+(layout.weights?.[id]??1),0)
      return (index?'右栏　':'左栏　')+column.map(id=>panelRegistry[id]?.name+
        (column.length>1?' '+Math.round((layout.weights?.[id]??1)/total*100)+'%':'')).join('、')
    }),
      '右栏宽度 '+layout.width+'%',value.custom.map((c:{name:string})=>c.name).join('、')].filter(Boolean).join('\n')
  }
  if(key.startsWith('review-drafts.')){
    type Review={text:string;versionLabel?:string;field?:string;excerpt?:string}
    const notes:Review[]=typeof value.text==='string'?[value]:Object.values(value)
    return notes.map(note=>[note?.versionLabel,note?.field,note?.excerpt&&'引用「'+note.excerpt+'」',note?.text]
      .filter(Boolean).join('\n')).join('\n\n')
  }
  if(key.startsWith('desk.outline.')&&!key.endsWith('.draft')){
    const other=JSON.parse(against??'{}')
    return Object.entries(value).flatMap(([kind,rows])=>
      (rows as {title:string;text:string}[]).flatMap((r,i)=>JSON.stringify(other[kind]?.[i])===JSON.stringify(r)
        ?[]:[kind+'　'+r.title+'\n'+r.text])).join('\n')
  }
  if(key.startsWith('worker.draft.'))return [value.name,value.model,value.prompt,
    ...Object.entries({skills:'Skills',mcp:'MCP',tools:'工具',hooks:'Hooks',delegates:'可派发'}).map(
      ([key,label])=>label+'　'+value[key].join('、'))].join('\n')
  return [value.title,value.name,value.reference,value.text,value.requirements,value.acceptance,value.prompt,
    value.parentId&&'子需求',value.revise&&'交付修改'].filter(Boolean).join('\n')
}
function preview(row:Conflict,local:boolean){
  const fields=local?row.local:row.other
  const lines=Object.entries(fields).filter(([name])=>row.unsaved||row.local[name]!==row.other[name])
    .sort(([a],[b])=>Number(a.startsWith('attachments.'))-Number(b.startsWith('attachments.')))
    .map(([key,value])=>{
      try {return textOf(key,value,(local?row.other:row.local)[key])}catch{return ''}
    })
  return lines.filter(Boolean).join('\n\n')||'此处没有内容'
}
function onTarget(id:string,sessions:Conversation[]){
  const [route,item]=location.hash.slice(1).split(/[/?]/)
  if(id.startsWith('draft.')){
    const session=id.slice(6)
    return route==='session'&&item===session||
      route==='project'&&sessions.some(s=>s.id===session&&s.projectId===item)
  }
  if(id.startsWith('proposal.'))return route==='session'
  if(id.startsWith('worker.draft.'))return route==='workflows'
  return route==='project'&&id.endsWith('.'+item)
}
const rowKey=(row:Conflict)=>row.copy??row.id
export function EditConflicts({sessions=[]}:{sessions?:Conversation[]}){
  const rows=useSyncExternalStore(subscribeConflicts,readConflicts).filter(r=>!r.copy||onTarget(r.id,sessions))
  const active=useSyncExternalStore(subscribeConflicts,readActive)
  const row=rows.find(r=>rowKey(r)===active)??rows[0]
  if(!row)return null
  const expanded=rowKey(row)===active
  const savedAt=row.saved?new Date(row.saved).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):''
  const target=row.id.startsWith('draft.')
    ?sessions.find(s=>s.id===row.id.slice(6))?.title
    :sessions.find(s=>s.projectId===row.id.split('.').at(-1))?.project
  const reason=row.failure==='quota'?'本机存储空间不足。':'无法写入本机存储。'
  const state=row.clearing&&row.unsaved?'旧稿仍在本机，重试只会清理旧稿。':
    row.temporary?'本窗口刷新后可恢复，关闭前请重试。':'关闭或刷新前请复制内容。'
  const status=row.unsaved?(row.clearing?'未清理':'未保存'):row.copy?'可恢复':'有两份修改'
  const subject=row.unsaved?'未保存的修改':'跨窗口编辑'
  const Icon=row.unsaved?HardDrive:Columns2
  const retry=<button onClick={()=>retrySave(row)}><RotateCw size={13}/>{row.unsaved?'重试保存':'重试备份'}</button>
  return <aside className="edit-difference" role="region" aria-label={subject} data-view={expanded}
    onKeyDown={e=>{if(expanded&&e.key==='Escape'){e.stopPropagation();revealConflict('')}}}>
    {!expanded?<><Icon size={15}/><span role="status">{row.title}{status}{rows.length>1?' · '+rows.length+' 项':''}</span>
      {row.unsaved&&retry}
      <button onClick={()=>revealConflict(rowKey(row))}>{row.unsaved?'详情':row.copy?'查看上次版本':'比较版本'}<ChevronRight size={13}/></button>
    </>:<>
      <header><Icon size={17}/><b>{row.title}{row.unsaved&&status}</b><small className="truncate" title={target}>{target??subject}</small>
        <button aria-label={row.unsaved?'收起保存详情':'收起版本比较'} onClick={()=>revealConflict('')}><X size={15}/></button>
      </header>
      {row.unsaved?<div className="copy-retry">
        <div role="alert">{reason}{state}</div>
        {!row.clearing&&<div className="copy-content" onContextMenu={e=>menuFor(e,[{label:'复制当前内容',icon:Copy,action:()=>void copyText(preview(row,true))}])}>{preview(row,true)}</div>}
        <div className="copy-actions">{retry}{!row.clearing&&<button onClick={()=>void copyText(preview(row,true))}><Copy size={13}/>复制内容</button>}</div>
      </div>:<div className="copy-pair">{[true,false].map(local=>{
        const text=preview(row,local)
        return <section key={String(local)} onContextMenu={e=>menuFor(e,[{label:'复制当前内容',icon:Copy,action:()=>void copyText(text)}])}>
          <b>{row.copy?(local?'上次未合并　'+savedAt:'当前版本'):(local?'本窗口':'其他窗口')}</b>
          <div className="copy-content">{text}</div>
          <button onClick={()=>chooseCopy(row,local)}>{row.copy?(local?'恢复到本窗口':'保留当前版本'):(local?'保留本窗口':'采用其他窗口')}</button>
        </section>
      })}</div>}
      {(!row.unsaved||rows.length>1)&&<footer><span>{row.unsaved?'还有其他修改待处理。':
        row.copy&&row.failure?reason+'上次版本仍保留，可稍后重试。':
        row.copy?'恢复只影响本窗口。保留当前版本会删除上次未合并的副本。':
        !row.durable?reason+state:row.failure?reason+'共享版本未更新，可再次选择。':'两份修改都已保留。选中后将更新共享版本。'}</span>
        {!row.unsaved&&!row.durable&&retry}
        {rows.length>1&&<button onClick={()=>revealConflict(rowKey(rows[(rows.indexOf(row)+1)%rows.length]))}>下一项<ChevronRight size={13}/></button>}
      </footer>}
    </>}
  </aside>
}
