import { useLayoutEffect, useRef, useState } from 'react'
import {
  ArrowDown, ArrowUp, Check, ChevronDown, ChevronLeft, ChevronRight, Copy, FileCode2, FileText, GitCommitHorizontal,
  ListChecks, MessageSquare, Minus, Network, Plus, TextSelect, WrapText, X,
} from 'lucide-react'
import type { Run } from '../data/runs'
import { IconButton } from '../shared/ui'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import { compareFile, directory, fileName, type Review } from './changes'
import './diff.css'

export function Counts({added,removed}: {added:number;removed:number}) {
  return <span className="line-counts" aria-label={`新增 ${added} 行，删除 ${removed} 行`} title={`新增 ${added} 行，删除 ${removed} 行`}>
    <span><Plus size={12}/>{added}</span>
    <span><Minus size={12}/>{removed}</span>
  </span>
}

export function CopyButton({value,label}: {value:string;label:string}) {
  const [status,setStatus] = useState<'copied'|'failed'>()
  async function copy() {
    setStatus(await copyText(value) ? 'copied' : 'failed')
    setTimeout(() => setStatus(undefined), 1600)
  }
  return <IconButton icon={status === 'copied' ? Check : Copy}
    label={status === 'copied' ? '已复制' : status === 'failed' ? '复制失败' : label}
    onClick={copy} size={15}/>
}

// Read the selection before the menu takes focus. Skip line numbers and diff decorations.
function selectedContent(container:HTMLElement, target:Element) {
  const selection = window.getSelection()
  if (!selection || selection.isCollapsed || !selection.rangeCount) return ''
  const range = selection.getRangeAt(0)
  if (!container.contains(range.commonAncestorContainer) || !range.intersectsNode(target)) return ''
  if (!target.closest('.file-lines')) return selection.toString()
  const pieces:string[] = []
  container.querySelectorAll<HTMLElement>('.source-text').forEach(span=>{
    if (!range.intersectsNode(span)) return
    const start = span.firstChild === range.startContainer ? range.startOffset : 0
    const end = span.firstChild === range.endContainer ? range.endOffset : undefined
    pieces.push((span.textContent ?? '').slice(start,end))
  })
  return pieces.join('\n')
}

type Props = {
  review:Review
  run:Run
  close:()=>void
  siblings?:{ index:number; total:number; switchFile:(idx:number)=>void }
  discuss?:()=>void
  locate:(run:Run,worker:string)=>void
}

export function Diff({ review, run, close, siblings, discuss, locate }: Props) {
  const {patch,commit,branch} = review
  const worker = run.workers.find(w => w.id === patch.workerId)!
  const diff = compareFile(patch)
  const [tab,setTab] = useState<'diff' | 'after' | 'before'>('diff')
  const [wrap,setWrap] = useState(true)
  const [source,setSource] = useState(false)
  const [change,setChange] = useState(-1)
  const scroll = useRef<HTMLDivElement>(null)
  const rows = diff.rows.filter(line => tab === 'diff' || (tab === 'after' ? line.newNumber : line.oldNumber))
  const hunks = rows.flatMap((row, i) =>
    row.kind !== 'same' && (i === 0 || rows[i-1].kind === 'same') ? [i] : [])
  useLayoutEffect(() => {
    if (tab !== 'diff' || !hunks.length) return
    const box = scroll.current!
    const first = box.querySelectorAll<HTMLElement>('.diff-line')[hunks[0]]
    if (first.offsetTop + 2 * first.offsetHeight > box.clientHeight) {
      box.scrollTop = first.offsetTop - 45
      setChange(0)
    }
  }, [tab, diff])

  function jump(direction:number) {
    const idx = change < 0 ? direction > 0 ? 0 : hunks.length-1 : (change+direction+hunks.length)%hunks.length
    setChange(idx)
    const box = scroll.current!
    const line = box.querySelectorAll<HTMLElement>('.diff-line')[hunks[idx]]
    box.scrollTop = line.offsetTop - 52
  }
  const doc = patch.path.endsWith('.md')
  const Icon = doc ? FileText : FileCode2
  function actions(container:HTMLElement,target:Element) {
    const selected = selectedContent(container,target)
    const line = target.closest('.diff-line')?.querySelector('.source-text')?.textContent
    const options:ContextAction[] = []
    if (selected) options.push({label:'复制选中文本',icon:TextSelect,shortcut:'Ctrl+C',action:()=>copyText(selected)})
    if (line) options.push({label:'复制当前行',icon:FileText,action:()=>copyText(line)})
    options.push({label:'复制文件路径',icon:Copy,action:()=>copyText(patch.path)})
    if (patch.before) options.push({label:'复制修改前内容',icon:FileText,action:()=>copyText(patch.before)})
    if (patch.after) options.push({label:'复制修改后内容',icon:FileText,action:()=>copyText(patch.after)})
    options.push(
      {label:wrap?'取消自动换行':'自动换行',icon:WrapText,separator:true,action:()=>setWrap(!wrap)},
      {label:source?'收起来源需求':'查看来源需求',icon:ListChecks,action:()=>setSource(!source)},
      {label:'定位来源 Worker',icon:Network,action:()=>locate(run,worker.id)},
    )
    if (discuss) options.push({label:'在会话中讨论',icon:MessageSquare,action:discuss})
    return options
  }
  return <section className="diff" aria-label="文件变更详情"
    onContextMenu={event=>menuFor(event,actions(event.currentTarget,event.target as Element))}>
    <header className="diff-head">
      <Icon size={18}/>
      <h2 className="truncate" title={patch.path}>{fileName(patch.path)}</h2>
      <div className="spacer"/>
      {siblings && siblings.total > 1 && <div className="file-step">
        <IconButton icon={ChevronLeft} size={16} label="上一个文件" disabled={!siblings.index}
          onClick={() => siblings.switchFile(siblings.index - 1)}/>
        <span>{siblings.index + 1} / {siblings.total}</span>
        <IconButton icon={ChevronRight} size={16} label="下一个文件" disabled={siblings.index === siblings.total-1}
          onClick={() => siblings.switchFile(siblings.index + 1)}/>
      </div>}
      <IconButton icon={X} label="关闭文件变更" onClick={close}/>
    </header>
    <div className="file-location">
      <GitCommitHorizontal size={15}/>
      <span className="truncate" title={branch}>{commit ?? branch}</span>
      <ChevronRight size={13}/><span className="truncate">{directory(patch.path) || '根目录'}</span>
      <CopyButton label="复制文件路径" value={patch.path}/>
    </div>
    <div className="diff-tools">
      <div className="switcher" role="group" aria-label="文件版本">
        {(['diff','before','after'] as const).map((key,i) => <button key={key} aria-pressed={key === tab}
          disabled={key !== 'diff' && !patch[key]} onClick={() => { setTab(key); setChange(-1) }}>
          {['差异','修改前','修改后'][i]}
        </button>)}
      </div>
      <div className="spacer"/>
      {tab === 'diff' && <Counts {...diff}/>}
      {tab === 'diff' && hunks.length > 1 && <div className="hunks">
        <IconButton icon={ArrowUp} size={15} label="上一处差异" onClick={() => jump(-1)}/>
        <IconButton icon={ArrowDown} size={15} label="下一处差异" onClick={() => jump(1)}/>
      </div>}
      <IconButton icon={WrapText} size={15} label="自动换行" aria-pressed={wrap} onClick={() => setWrap(!wrap)}/>
    </div>
    <div key={tab} ref={scroll} className={'file-lines' + (doc ? ' prose' : '') + (wrap ? ' wrap' : '')}
      role="region" aria-label="文件内容" tabIndex={0}>
      <div className={'code-content ' + (tab === 'diff' ? 'unified' : tab)}>
        {rows.map((row,i) => <div key={i} className={'diff-line ' + (tab === 'diff' ? row.kind : 'same')
          + (hunks[change] === i ? ' jumped' : '')}>
          {tab !== 'after' && <span className="line-no">{row.oldNumber}</span>}
          {tab !== 'before' && <span className="line-no">{row.newNumber}</span>}
          {tab === 'diff' && <span className="diff-sign">
            {row.kind === 'add' ? <Plus size={12} aria-label="新增"/> : row.kind === 'remove' ? <Minus size={12} aria-label="删除"/> : null}
          </span>}
          <span className="source-text">{row.text}</span>
        </div>)}
      </div>
    </div>
    <footer className="diff-footer">
      <div className="related">
        <button className="source-requirement" aria-expanded={source} onClick={() => setSource(!source)}>
          <ListChecks size={17}/>
          <span className="truncate">{worker.task}</span>
          <ChevronDown size={14}/>
        </button>
        <span className="spacer"/>
        <IconButton label="定位来源 Worker" icon={Network} onClick={() => locate(run, worker.id)}/>
        {discuss && <button className="discuss" onClick={discuss}><MessageSquare size={15}/>在会话中讨论</button>}
      </div>
      {source && <div className="related-detail">
        <small>{worker.name}收到的需求原文</small>
        <p>{worker.instruction}</p>
      </div>}
    </footer>
  </section>
}

