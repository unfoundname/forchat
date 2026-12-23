import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react'
import { ChevronDown, ChevronLeft, ChevronRight, Copy, FileText, Quote } from 'lucide-react'
import { fileBlob, type FileItem } from '../files/files'
import { selectionIn } from '../files/fileAnchors'
import { copyText, menuFor } from '../shared/context'
import { IconButton } from '../shared/ui'
import { textHunks, type TextHunk } from './textHunks'
import './evidenceDiff.css'

type Source={id:string;version:number;title:string;file:FileItem;field:string}
type Props={
  base:Source
  current:Source
  select:(id:string)=>void
  quote:(id:string,field:string,text:string,file:FileItem,offset?:number)=>void
  openFile:(id:string,file:FileItem)=>void
}
type Hunk=TextHunk & {aLine:number;bLine:number}
type Difference={texts:string[];hunks:Hunk[]}

// The hunks are ordered, so both line cursors advance only once per file.
function lines(text:string) {
  let line=1,cursor=0
  return (to:number)=>{
    while(cursor<to) {
      const c=text[cursor++]
      if(c==='\n'||c==='\r'&&text[cursor]!=='\n')line++
    }
    return line
  }
}

async function compareFiles(a:FileItem,b:FileItem):Promise<Difference> {
  const texts=await Promise.all([a,b].map(async file=>{
    const bytes=new Uint8Array(await (await fileBlob(file)).arrayBuffer())
    const encoding=bytes[0]===0xff&&bytes[1]===0xfe?'utf-16le':bytes[0]===0xfe&&bytes[1]===0xff?'utf-16be':'utf-8'
    if(encoding==='utf-8'&&bytes.includes(0))throw new Error()
    return new TextDecoder(encoding,{fatal:true}).decode(bytes)
  }))
  const aLine=lines(texts[0]),bLine=lines(texts[1])
  const hunks=textHunks(texts[0],texts[1]).map(h=>({...h,aLine:aLine(h.aStart),bLine:bLine(h.bStart)}))
  return {texts,hunks}
}

// Keep visible text identical to the file. Ellipses, whitespace labels and
// empty-side markers are pseudo-elements and never enter a quoted range.
function fragment(text:string,start:number,end:number,expanded:boolean) {
  let offset=start,limit=end
  while(offset>0&&start-offset<36&&!/[\r\n]/.test(text[offset-1]))offset--
  while(limit<text.length&&limit-end<48&&!/[\r\n]/.test(text[limit]))limit++
  if(/[\uDC00-\uDFFF]/.test(text[offset]))offset--
  if(/[\uDC00-\uDFFF]/.test(text[limit]))limit++
  let stop=Math.min(end,start+(expanded?16384:180))
  if(stop<end&&(/[\uDC00-\uDFFF]/.test(text[stop])||text[stop]==='\n'&&text[stop-1]==='\r'))stop++
  const changed=text.slice(start,stop)
  const marker=!changed?'此处为空':changed==='\n'?'LF':changed==='\r\n'?'CRLF':changed==='\r'?'CR':
    changed==='\t'?'制表符':/^ +$/.test(changed)?changed.length+' 个空格':undefined
  return {before:text.slice(offset,start),changed,after:stop<end?'':text.slice(end,limit),marker,offset,
    cutStart:offset>0&&!/[\r\n]/.test(text[offset-1]),cutEnd:stop<end||limit<text.length&&!/[\r\n]/.test(text[limit]),
    clipped:stop<end}
}

function excerpt(node:Element|null) {
  const fragment=node?.querySelector('p')
  return fragment?selectionIn(fragment):undefined
}

function operation(h:Hunk) {
  return h.aStart===h.aEnd?'新增':h.bStart===h.bEnd?'删除':'修改'
}

// An ordinary quote carries the file and position only. A deliberate text
// selection supplies an excerpt, even if it spans the highlighted boundary.
export function EvidenceDiff({base,current,quote,openFile,select}:Props) {
  const [open,toggle]=useState(false)
  const [diff,setDiff]=useState<Difference|null>()
  const [index,setIndex]=useState(0)
  const [expanded,expand]=useState(false)
  const root=useRef<HTMLDivElement>(null)
  const opener=useRef<HTMLButtonElement>(null)
  const a=base.file,b=current.file
  useEffect(()=>{
    if(!open)return
    let active=true
    compareFiles(a,b).then(result=>{if(active)setDiff(result)},()=>{if(active)setDiff(null)})
    return ()=>{active=false}
  },[open,a.id,b.id])

  const count=diff?.hunks.length??0
  const active=diff?.hunks[index]
  useLayoutEffect(()=>{
    const box=root.current?.closest<HTMLElement>('.dm-scroll')
    const header=box?.querySelector<HTMLElement>('.dm-headings')
    if(!box||!root.current||!header||!open||diff===undefined)return
    const rect=root.current.getBoundingClientRect()
    const top=header.getBoundingClientRect().bottom+5
    const bottom=box.getBoundingClientRect().bottom-8
    if(rect.top<top||rect.bottom>bottom)box.scrollTop+=Math.min(rect.top-top,rect.bottom-bottom)
  },[open,diff,index,expanded])

  function show(value:boolean) {
    if(value)select(current.id)
    setDiff(undefined)
    setIndex(0)
    expand(false)
    toggle(value)
  }
  function jump(target:number) {
    if(count<2)return
    select(current.id)
    expand(false)
    setIndex((target+count)%count)
  }
  function keys(event:KeyboardEvent) {
    if(event.altKey||event.ctrlKey||event.metaKey||event.shiftKey)return
    if(event.key==='Escape'&&open) {
      show(false)
      opener.current?.focus({preventScroll:true})
    } else if(count<2)return
    else if(event.key==='ArrowLeft')jump(index-1)
    else if(event.key==='ArrowRight')jump(index+1)
    else if(event.key==='Home')jump(0)
    else if(event.key==='End')jump(count-1)
    else return
    event.stopPropagation()
    event.preventDefault()
  }
  function context(event:MouseEvent) {
    menuFor(event,[
      ...(count>1?[
        {label:'上一处附件差异',icon:ChevronLeft,action:()=>jump(index-1)},
        {label:'下一处附件差异',icon:ChevronRight,action:()=>jump(index+1)},
        {label:'跳到首处差异',disabled:index===0,action:()=>jump(0)},
        {label:'跳到末处差异',disabled:index===count-1,action:()=>jump(count-1)},
      ]:[]),
      {label:open?'收起差异':'查看附件差异',action:()=>show(!open)},
    ])
  }
  const Arrow=open?ChevronDown:ChevronRight
  const line=active&&(active.bStart===active.bEnd?active.aLine:active.bLine)
  return <div className="dm-file-diff" ref={root}>
    <div className="dm-hunk-bar" onKeyDown={keys} onContextMenu={context}>
      <button ref={opener} className="dm-diff-toggle" aria-expanded={open} onClick={()=>show(!open)}>
        <Arrow size={13}/>{!open?'查看首处差异':!active?'收起差异':index===0?'首处差异 · 第 '+line+' 行':operation(active)+' · 第 '+line+' 行'}
      </button>
      {count>1&&<div className="dm-hunk-nav" role="group" aria-label="附件差异导航">
        <IconButton icon={ChevronLeft} size={14} label="上一处附件差异" onClick={()=>jump(index-1)}/>
        <small role="status">{index+1} / {count}</small>
        <IconButton icon={ChevronRight} size={14} label="下一处附件差异" onClick={()=>jump(index+1)}/>
      </div>}
    </div>
    {open&&(diff===undefined?<small>正在读取…</small>:!diff?<small>无法展示文本差异，请打开原文件核对。</small>:
      !active?<small>解码后的文本一致，文件编码或字节标记有差异。</small>:
      [base,current].map(({id,version,title,file,field},i)=>{
        const start=i?active.bStart:active.aStart,end=i?active.bEnd:active.aEnd
        const row=i?active.bLine:active.aLine
        const part=fragment(diff.texts[i],start,end,expanded)
        const gap=start===end
        const location=gap&&start===diff.texts[i].length?'文件末尾':
          '第 '+row+' 行'+(gap&&(!start||/[\r\n]/.test(diff.texts[i][start-1]))?'前':'')
        const cite=(selection:ReturnType<typeof excerpt>)=>{
          const offset=selection?part.offset+selection.offset:start
          const selectedLine=row+(diff.texts[i].slice(start,offset).match(/\r\n?|\n/g)?.length??0)
          quote(id,field+' · 第 '+selectedLine+' 行',selection?.value??'',file,offset)
        }
        return <div className="dm-fragment" key={id+'-'+index} data-run-id={id} data-operation={operation(active)}
          onClick={e=>e.stopPropagation()} onContextMenu={e=>{
            const selection=excerpt(e.currentTarget)
            menuFor(e,[
              {label:selection?'引用所选文字':'引用文件',icon:Quote,action:()=>cite(selection)},
              {label:'查看文件',icon:FileText,action:()=>openFile(id,file)},
              ...(selection?[{label:'复制所选文字',icon:Copy,action:()=>copyText(selection.value)}]:[]),
            ])
          }}>
          <div><button className="truncate" title={title+' · '+field} onClick={()=>openFile(id,file)}>
            {i===0?'基准 ':''}V{version}{base.version===current.version?' · '+title:''}</button>
            <small>{index===0&&!gap&&(i||operation(active)==='删除')?operation(active)+' · ':''}{location}</small>
            <IconButton label={'引用 V'+version+' 差异来源 · '+title} icon={Quote} size={13}
              onMouseDown={e=>e.preventDefault()} onClick={e=>cite(excerpt(e.currentTarget.closest('.dm-fragment')))}/>
          </div>
          <p data-cut-start={part.cutStart} data-cut-end={part.cutEnd}>{part.before}
            <mark data-marker={gap?i?'已删除':'插入点':part.marker}>{part.changed}</mark>{part.after}</p>
          {(part.clipped||expanded&&end-start>180)&&
            <button className="dm-hunk-more" onClick={()=>part.clipped&&expanded?openFile(id,file):expand(!expanded)}>
              {expanded?part.clipped?'打开文件查看后续内容':'收起长段落':'展开长段落'}</button>}
        </div>
      }))}
  </div>
}
