import { useLayoutEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, BookOpenText, Check, Copy, Ellipsis, Paperclip, Pencil, Plus,
  Quote, RotateCcw, ScanSearch, Trash2, UserRound, X } from 'lucide-react'
import type { Repository } from '../data/repositories'
import { samples } from '../data/sessionSamples'
import { usePreference } from '../shared/preferences'
import { copyText, menuFor } from '../shared/context'
import { IconButton, Menu } from '../shared/ui'
import './outlinePanel.css'

const kinds=['章节','人物','伏笔','素材'] as const
type Kind=typeof kinds[number]
type Item={id:string;title:string;text:string}
type Collection=Record<Kind,Item[]>
type Draft=Item & {kind:Kind}
const icons={章节:BookOpenText,人物:UserRound,伏笔:ScanSearch,素材:Paperclip}
function initial(repo:Repository):Collection {
  const blank:Collection={章节:[],人物:[],伏笔:[],素材:[]}
  if(repo.id!=='harbor')return blank
  const sections=samples.harbor.paragraphs
  return {
    章节:sections.map((part,i)=>({...part,id:'chapter-'+i})),
    人物:[
      {id:'keeper',title:'守塔人',text:samples.lighthouse.paragraphs.map(p=>p.text).join('\n\n')},
      {id:'sorter',title:'分拣员',text:'在退信袋里找到湿信封，沿投递单追查旧船厂与灯塔。'},
      {id:'postman',title:'邮差',text:'每天落潮时推车来灯塔喝茶，赶不上回程的船时会留宿。'},
    ],
    伏笔:[
      {id:'stamp',title:'旧邮戳的缺口',text:'第三章露出缺口，第七章让人误认旧船厂，第十二章与代收簿上的残弧重合。'},
      {id:'secret',title:'被水泡过的姓名',text:'卷末只揭开寄信地点。寄件人栏的水渍留下悬念。'},
    ],
    素材:[
      {id:'tide',title:'潮汐表',text:'末班船提前离港，半个钟头后潮水才漫过石堤。'},
      {id:'letter',title:'退信袋里的信封',text:'信封的收件人一栏空着，背面有邮差的笔迹。'},
    ],
  }
}

export function OutlinePanel({repo,onReference}:{repo:Repository;onReference:(title:string,body:string)=>void}) {
  const key='desk.outline.'+repo.id
  const [items,write]=usePreference<Collection>(key,initial(repo))
  const [category,change]=usePreference<Kind>(key+'.kind','章节')
  const [draft,edit]=usePreference<Draft|null>(key+'.draft',null)
  const [removed,restore]=useState<{kind:Kind;item:Item;index:number}>()
  const title=useRef<HTMLInputElement>(null)
  const list=useRef<HTMLDivElement>(null)
  const kind=draft?.kind??category
  const rows=items[kind]
  const Icon=icons[kind]
  const begin=(item?:Item)=>edit({kind,...item??{id:crypto.randomUUID(),title:'',text:''}})
  useLayoutEffect(()=>{title.current?.focus({preventScroll:true})},[draft?.id])
  function locate(id:string) {
    requestAnimationFrame(()=>{
      const entry=list.current?.querySelector<HTMLElement>('[data-entry="'+CSS.escape(id)+'"]')
      entry?.querySelector('button')?.focus({preventScroll:true})
      entry?.scrollIntoView({block:'nearest'})
    })
  }
  function save() {
    if(!draft?.title.trim())return
    const item:Item={id:draft.id,title:draft.title.trim(),text:draft.text.trim()}
    const updated=rows.some(r=>r.id===item.id)?rows.map(r=>r.id===item.id?item:r):[...rows,item]
    write({...items,[kind]:updated})
    edit(null)
    locate(item.id)
  }
  function shift(index:number,by:number) {
    if(!rows[index+by])return
    const next=rows.slice()
    next.splice(index+by,0,...next.splice(index,1))
    write({...items,[kind]:next})
    locate(rows[index].id)
  }
  function undo() {
    if(!removed)return
    const next=items[removed.kind].slice()
    next.splice(removed.index,0,removed.item)
    write({...items,[removed.kind]:next})
    change(removed.kind)
    restore(undefined)
    locate(removed.item.id)
  }
  if(draft)return <form className="wp-outline wp-outline-editor" onSubmit={e=>{e.preventDefault();save()}}
    onKeyDown={e=>{
      if(e.nativeEvent.isComposing||e.keyCode===229)return
      if(e.key==='Escape'){
        e.preventDefault();e.stopPropagation()
        e.currentTarget.closest('.desk-panel')?.querySelector<HTMLElement>('.desk-handle')?.focus()
      }
      if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();save()}
    }}>
    <div className="wo-tools">
      <Icon size={15}/>
      <input ref={title} aria-label={kind+'标题'} placeholder={kind+'标题'} maxLength={150}
        value={draft.title} onChange={e=>edit({...draft,title:e.target.value})}/>
      <IconButton icon={X} size={14} label="取消编辑" type="button" onClick={()=>edit(null)}/>
      <button type="submit" className="wo-save" disabled={!draft.title.trim()} aria-label={'保存'+kind}>
        <Check size={15}/>保存
      </button>
    </div>
    <textarea aria-label={kind+'内容'} placeholder={'填写'+kind+'内容…'} value={draft.text}
      onChange={e=>edit({...draft,text:e.target.value})}/>
  </form>
  return <div className="wp-outline">
    <div className="wo-tools" role="group" aria-label="创作分类">
      {kinds.map(k=><button key={k} aria-pressed={kind===k} className="wo-category"
        onClick={()=>change(k)}>{k}</button>)}
      <span className="spacer"/>
      {removed&&<IconButton icon={RotateCcw} label={'恢复删除的'+removed.kind} size={15} onClick={undo}/>}
      <IconButton icon={Plus} size={16} label={'新建'+kind} onClick={()=>begin()}/>
    </div>
    <div className="wo-list" ref={list} key={kind}>
      {!rows.length&&<button className="wo-empty" onClick={()=>begin()}><Plus size={15}/>添加第一条{kind}</button>}
      {rows.map((item,i)=>{
        const choices=[
          {label:'编辑'+kind,icon:Pencil,action:()=>begin(item)},
          {label:'引用到会话',icon:Quote,action:()=>onReference(item.title,item.text||item.title)},
          {label:'复制内容',icon:Copy,action:()=>void copyText([item.title,item.text].join('\n'))},
          {label:'上移',icon:ArrowUp,action:()=>shift(i,-1),separator:true,disabled:i===0},
          {label:'下移',icon:ArrowDown,action:()=>shift(i,1),disabled:i===rows.length-1},
          {label:'删除'+kind,icon:Trash2,separator:true,action:()=>{
            restore({kind,item,index:i})
            write({...items,[kind]:rows.filter(row=>row.id!==item.id)})
          }},
        ]
        return <div className="wo-entry" data-entry={item.id} key={item.id} onContextMenu={e=>menuFor(e,choices)}>
          <button className="wo-open" title={item.title} aria-label={item.title} onClick={()=>begin(item)}
            onKeyDown={e=>{
              if(!e.altKey||!['ArrowUp','ArrowDown'].includes(e.key))return
              e.preventDefault()
              shift(i,e.key==='ArrowUp'?-1:1)
            }}>
            {kind==='章节'?<span className="wo-order">{String(i+1).padStart(2,'0')}</span>:<Icon size={16}/>}
            <span className="wo-copy">
              <b className="truncate">{item.title}</b>
              {item.text&&<small className="truncate">{item.text}</small>}
            </span>
          </button>
          <Menu label={item.title+'操作'} className="icon-button" choices={choices.filter(c=>!c.disabled)}>
            <Ellipsis size={15}/>
          </Menu>
        </div>
      })}
    </div>
  </div>
}
