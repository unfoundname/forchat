import { Fragment, type ReactNode } from 'react'
import { Copy, Quote, X } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { menuFor,copyText } from '../shared/context'
import type { TextHunk } from './textHunks'
import type { Match,ReviewRow } from './reviewMatches'
import type { Version } from './versionModel'
import { selectionIn } from '../files/fileAnchors'

export function ChangeText({text,edits,base,selected}:{
  text:string;edits?:TextHunk[];base:boolean;selected?:number
}) {
  if(!edits?.length)return <>{text}</>
  let offset=0
  const parts:ReactNode[]=[]
  edits.forEach((h,i)=>{
    const start=base?h.aStart:h.bStart,end=base?h.aEnd:h.bEnd
    const original=text.slice(start,end)
    parts.push(<Fragment key={i}>{text.slice(offset,start)}<mark
      className="dm-edit" data-edit-index={i} data-empty={!original||undefined}
      data-current={selected===i||undefined} data-large={original.length>160||undefined}
      title={original?'定位这处改动':base?'此处有新增内容':'此处已删除内容'}>{original}</mark></Fragment>)
    offset=end
  })
  return <>{parts}{text.slice(offset)}</>
}

// Always use the exact offsets into the source version. Visual clipping of a
// long fragment must not move an anchor to another copy of the same phrase.
export function ChangedPassage({row,match,versions,quote,close}:{
  row:ReviewRow;match:Match;versions:Version[];close:()=>void
  quote:(column:number,text:string,offset:number,feedbackTo?:number)=>void
}) {
  const {col,edit}=match
  if(col<=0||!versions[col])return null
  const current=row.cells[col],base=row.cells[0]
  const cut=edit!==undefined?row.edits[col]?.[edit]:undefined
  if(!cut&&(!row.changes[col]||base&&current))return null
  if(current?.files||base?.files||current?.prototype||base?.prototype)return null
  const from=cut?.aStart??0,to=cut?.aEnd??base?.text.length??0
  const start=cut?.bStart??0,stop=cut?.bEnd??current?.text.length??0
  const type=from===to?'新增':start===stop?'移除':'替换'
  function fragment(i:number,x:number,y:number) {
    const value=row.cells[i]?.text??''
    const raw=value.slice(x,y)
    const version=versions[i].version
    const label=versions.some((v,n)=>n!==i&&v.version===version)?'第 '+(i+1)+' 列':'V'+version
    const deleted=i===col&&start===stop&&to>from?base?.text.slice(from,to):undefined
    const text=raw.trim()
    const before=Array.from(value.slice(Math.max(0,x-24),x)).slice(-8).join('').split(/[。！？\n]/).at(-1)!
    const after=Array.from(value.slice(y,y+24)).slice(0,10).join('').split(/[。！？\n]/)[0]
    const description=raw.replaceAll('\r','CR').replaceAll('\n','LF ').replaceAll('\t','制表符 ').replaceAll(' ','空格')
    const shown=text||!raw?raw:description
    function selected(node:HTMLElement) {
      if(!text)return
      const excerpt=selectionIn(node.querySelector('span')!)
      if(excerpt)return {...excerpt,offset:excerpt.offset-before.length}
    }
    function select(selection?:{value:string;offset:number}) {
      const part=selection??{value:text,offset:raw.length-raw.trimStart().length}
      quote(i,part.value,x+part.offset)
    }
    return <div className="dm-fragment-line" data-run-id={versions[i].run.id} onContextMenu={event=>{
      if(!text)return
      const range=selected(event.currentTarget)
      menuFor(event,[
        {label:range?'引用所选文字':'引用 '+label+' 改动',icon:Quote,action:()=>select(range)},
        {label:range?'复制所选文字':'复制改动',icon:Copy,action:()=>copyText(range?.value??raw)},
      ])
    }}>
      <b>{label}</b>
      <span className="truncate" title={raw||'此版无对应文字'}>{raw?<>{before}<mark>{shown}</mark>{after}</>:'此处为空'}</span>
      {deleted?.trim()&&<button className="dm-feedback-removed" aria-label={'向 '+label+' 反馈删除'} onClick={()=>quote(0,deleted,from,col)}>
        <Quote size={12}/>反馈删除
      </button>}
      {text&&<IconButton label={'引用 '+label+' 改动'} icon={Quote} size={13} onMouseDown={e=>e.preventDefault()}
        onClick={e=>select(selected(e.currentTarget.parentElement!))}/>}
    </div>
  }
  return <div className="dm-passage" role="region" aria-label="当前改动">
    <small title={row.label}>{type}</small>
    {fragment(0,from,to)}
    {fragment(col,start,stop)}
    <IconButton label="收起当前改动" icon={X} size={14} onClick={close}/>
  </div>
}
