import { Fragment, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import {
  Activity, Bookmark, Check, ChevronDown, ChevronRight, Layers, ChevronsDownUp, ChevronsUpDown, CircleDashed, FileDiff, Inbox, ListFilter, MessagesSquare,
  Search, SquareDashed, X, Clock3, Pause, CircleAlert, CircleStop, MessageSquareReply, ClipboardList, ListChecks,
  Copy, ChevronUp, FolderTree,
} from 'lucide-react'
import { Glyph, type GlyphName } from '../shared/Glyph'
import { usePreference } from '../shared/preferences'
import { IconButton, Menu } from '../shared/ui'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { filterForest, stages, type Forest, type Need } from './model'
import type { ReactNode } from 'react'
import './tree.css'

const topics:Record<string,GlyphName> = {
  voice:'headset',room:'orchestrator',search:'search',transfer:'archive',notify:'audio',
  profile:'review',unread:'browser',harbor:'book',lighthouse:'write',sources:'document',portfolio:'image',
}
const symbols = {
  proposed:ClipboardList, pending:SquareDashed, queued:Clock3, running:Activity, waiting:CircleDashed,
  paused:Pause, checking:ListChecks, stopped:CircleStop, failed:CircleAlert, feedback:MessageSquareReply,
  done:Check, review:Inbox,
}

export function Stage({node}:{node:Need}) {
  const Icon = symbols[node.stage]
  return <span className={'need-stage stage-' + node.stage} title={stages[node.stage]}>
    <Icon size={14}/><span>{stages[node.stage]}</span>
  </span>
}

type Props = {
  forest:Forest
  scopeKey:string
  selected?:string
  select:(id?:string)=>void
  inline?:(node:Need)=>ReactNode
}

function initialExpanded(forest:Forest) {
  const active = forest.roots.filter(root => root.stage === 'running' && root.children.length)
  const initial = active.length ? active.slice(0,2) : forest.roots.slice(0,1)
  return initial.flatMap(root => {
    const branch = root.children.find(child => child.children.length)
    return branch ? [root.id,branch.id] : [root.id]
  })
}

export function RequirementTree({forest,scopeKey,selected,select,inline}:Props) {
  const [expanded,setExpanded] = usePreference('tree.' + scopeKey,initialExpanded(forest))
  const [text,setText] = useState('')
  const [stage,setStage] = useState('')
  const [owner,setOwner] = useState('')
  const [rootId,setRoot] = useState('')
  const activeRoot = forest.roots.find(n=>n.id===rootId)
  const [folded,setFolded] = useState<string[]>([])
  const list = useRef<HTMLDivElement>(null)
  const query = useMemo(() => filterForest(forest,text,stage,owner,rootId),[forest,text,stage,owner,rootId])
  function changeFilter(nextText:string, nextStage:string, nextOwner:string, root=rootId) {
    const focus = nextOwner && nextOwner !== activeRoot?.owner.id ? '' : root
    setRoot(focus)
    setText(nextText)
    setStage(nextStage)
    setOwner(nextOwner)
    setFolded([])
    const next = filterForest(forest,nextText,nextStage,nextOwner,focus)
    if (selected && next && !next.visible.has(selected)) select()
  }
  const branches = forest.groups.filter(n => !query || n.children.some(c => query.visible.has(c.id)))
  const open = (id:string) => query ? !folded.includes(id) : expanded.includes(id)
  const hasExpanded = branches.some(b => open(b.id))
  function expandAll(expand:boolean) {
    const ids = branches.map(b => b.id)
    if (query) setFolded(expand ? [] : ids)
    else setExpanded(expand ? ids : [])
    if (!expand && selected && forest.byId.get(selected)?.parentId) select()
  }
  function depth(limit:number) {
    const show = branches.filter(b=>b.ancestors.length<limit).map(b=>b.id)
    if (query) setFolded(branches.map(n=>n.id).filter(id=>!show.includes(id)))
    else setExpanded(show)
    if (selected && (forest.byId.get(selected)?.ancestors.length ?? 0)>limit) select()
  }
  function toggle(node:Need) {
    const next = (items:string[]) => items.includes(node.id) ? items.filter(id => id !== node.id) : [...items,node.id]
    if (query) setFolded(next)
    else setExpanded(next)
    if (selected && forest.byId.get(selected)?.ancestors.includes(node) && open(node.id)) select()
  }
  function clear() {
    setText(''); setStage(''); setOwner(''); setFolded([]); setRoot('')
  }
  function actions(node:Need, hasChildren:boolean, isOpen:boolean):ContextAction[] {
    const root=node.ancestors[0] ?? node
    const focused=selected===node.id
    const choices:ContextAction[]=[
      {label:focused?'关闭需求详情':'查看需求详情',icon:ListChecks,action:()=>select(focused?undefined:node.id)},
    ]
    if(hasChildren)choices.push({label:isOpen?'收起子需求':'展开子需求',icon:isOpen?ChevronUp:ChevronDown,action:()=>toggle(node)})
    if(node.parentId)choices.push({label:'查看上级需求',icon:ChevronUp,action:()=>select(node.parentId)})
    if(rootId||forest.roots.length>1)choices.push(rootId
      ? {label:'全部主需求',icon:FolderTree,action:clear}
      : {label:'只看这项主需求',icon:FolderTree,action:()=>changeFilter('','','',root.id)})
    choices.push({label:'复制需求名称',icon:Copy,action:()=>copyText(node.title),separator:true})
    if(node.worker)choices.push({label:'复制下发需求',icon:Copy,action:()=>copyText(node.worker!.instruction)})
    else if(node.turn)choices.push({label:'复制用户原话',icon:Copy,action:()=>copyText(node.turn!.proposal?.original || node.turn!.body)})
    return choices
  }
  // Opening a link from a commit, a conversation or a new request must reveal its whole ancestry.
  useLayoutEffect(() => {
    const node = selected && forest.byId.get(selected)
    if (!node) return
    const path = node.ancestors.map(n => n.id)
    if (query && !query.visible.has(node.id)) clear()
    if (path.some(id => !expanded.includes(id))) setExpanded(old => [...new Set([...old,...path])])
    setFolded(old => old.filter(id => !path.includes(id)))
    const frame = requestAnimationFrame(() => {
      const el = list.current?.querySelector<HTMLElement>('[aria-current="true"]')
      el?.scrollIntoView({block:'nearest',inline:'nearest'})
    })
    return () => cancelAnimationFrame(frame)
  },[selected])
  function keyDown(e:KeyboardEvent, node:Need, hasChildren:boolean) {
    if (!['ArrowDown','ArrowUp','ArrowLeft','ArrowRight','Home','End'].includes(e.key)) return
    e.preventDefault()
    const rows = Array.from(list.current!.querySelectorAll<HTMLButtonElement>('button.need-name'))
    const position = rows.indexOf(e.currentTarget as HTMLButtonElement)
    if (e.key === 'Home') rows[0]?.focus()
    if (e.key === 'End') rows.at(-1)?.focus()
    if (e.key === 'ArrowDown') rows[position + 1]?.focus()
    if (e.key === 'ArrowUp') rows[position - 1]?.focus()
    if (e.key === 'ArrowRight' && hasChildren) {
      if (open(node.id)) rows[position + 1]?.focus()
      else toggle(node)
    }
    if (e.key === 'ArrowLeft') {
      if (hasChildren && open(node.id)) toggle(node)
      else if (node.parentId) rows.find(row => row.dataset.need === node.parentId)?.focus()
    }
  }
  function items(nodes:Need[],levels:boolean[] = []): ReactNode {
    const visible = query ? nodes.filter(node => query.visible.has(node.id)) : nodes
    return visible.map((node,i) => {
      const more = i !== visible.length-1
      const hasChildren = node.children.some(child => !query || query.visible.has(child.id))
      const isOpen = hasChildren && open(node.id)
      const focus = node.id === selected
      const child = node.parentId !== undefined
      const stub = !!node.turn
      const action = node.stage === 'proposed' ? '等待确认需求和验收条件'
        : node.worker?.action ?? node.turn?.reference ?? '已记录，等待派发'
      return <Fragment key={node.id}>
        <div onContextMenu={e=>menuFor(e,actions(node,hasChildren,isOpen))}
          className={'need-row need-grid' + (child ? '' : ' root-need') + (focus ? ' focused' : '') +
          (query && !query.matched.has(node.id) ? ' context-need' : '') + (stub ? ' record' : '')}>
          <div className="need-lead">
            <div aria-hidden="true" className="guides">
              {levels.map((line,j) => <span key={j} className={j === levels.length-1 ? (more ? 'tee' : 'elbow') : line ? 'line' : ''}/>)}
            </div>
            {hasChildren ? <button className="twisty" aria-label={(isOpen ? '收起' : '展开') + node.title}
              aria-expanded={isOpen} onClick={() => toggle(node)}><ChevronRight size={14}/></button> :
              <div className="end-point" aria-hidden="true"><i/></div>}
            <button className="need-name" data-need={node.id} data-level={node.ancestors.length} aria-current={focus} onKeyDown={e => keyDown(e,node,hasChildren)}
              onClick={() => select(focus ? undefined : node.id)} title={node.title}>
              {node.worker ? <Glyph glyph={(!child && node.run && topics[node.run.id]) || node.worker.glyph}/> : <Bookmark size={17}/>}
              <span className="truncate">{node.title}</span>
              {node.size > 1 && <small title={`${node.size-1} 项子需求`}>{node.size-1}</small>}
            </button>
          </div>
          <button className="need-rest" onClick={() => select(focus ? undefined : node.id)} tabIndex={-1}
            aria-label={'查看详情 ' + node.title}>
            <span className="need-action truncate">{action}</span>
            <span className="need-assignee truncate">{node.worker?.name ?? '未分配'}</span>
            <span className="need-files">{node.files.length > 0 && <><FileDiff size={14}/>{node.files.length}</>}</span>
            <Stage node={node}/>
          </button>
        </div>
        {focus && inline?.(node)}
        {isOpen && items(node.children,levels.length ? [...levels.slice(0,-1),more,false] : [false])}
      </Fragment>
    })
  }
  const headline = query ?
    (activeRoot && !text && !stage ? activeRoot.title + '（' + activeRoot.size + ' 项）' : '匹配 ' + query.matched.size + ' 项') :
    forest.roots.length + ' 项主需求，' + (forest.byId.size - forest.roots.length) + ' 项子需求'
  const available = new Set([...forest.byId.values()].map(n => n.stage))
  const stageList = Object.entries(stages).filter(([id]) => id === stage || available.has(id as Need['stage']))
  const multi = forest.sessions.length > 1
  const ownerName = forest.sessions.find(s => s.id === owner)?.title
  return <section className={'requirements' + (inline?' inline-tree':'')} aria-label="需求记录">
    <div className="tree-tools">
      <label className="need-search">
        <Search size={16}/><input value={text} aria-label="搜索需求" placeholder="搜索需求、Worker 或文件"
          onKeyDown={e => {if (e.key === 'Escape' && text) {e.stopPropagation(); setText(''); setFolded([])}}}
          onChange={e => changeFilter(e.target.value,stage,owner)}/>
      </label>
      {query && <IconButton icon={X} label="清除需求筛选" size={15} onClick={clear}/>}
      {multi && <Menu label="按会话筛选需求" className="scope-filter"
        choices={[{id:'',title:'全部会话'}, ...forest.sessions].map(s => ({
          label:s.title,selected:owner===s.id,action:()=>changeFilter(text,stage,s.id),
        }))}><MessagesSquare size={15}/><span className="truncate">{ownerName || '全部会话'}</span></Menu>}
      <Menu label="按状态筛选需求" className="scope-filter" choices={[[ '', '全部状态'],...stageList].map(([id,label]) => ({
        label,selected:stage===id,action:()=>changeFilter(text,id,owner),
      }))}><ListFilter size={16}/><span>{stage ? stages[stage as keyof typeof stages] : '全部状态'}</span></Menu>
      {forest.groups.length>1 && <Menu className="icon-button" label="按层级展开" choices={[
        {label:'只看主需求',action:()=>expandAll(false)},
        {label:'展开一级子需求',action:()=>depth(1)},
        {label:'展开二级子需求',action:()=>depth(2)},
        {label:'展开全部层级',action:()=>expandAll(true)},
      ]}><Layers size={16}/></Menu>}
      <IconButton label={hasExpanded ? '收起所有需求' : '展开所有需求'}
        icon={hasExpanded ? ChevronsDownUp : ChevronsUpDown} onClick={() => expandAll(!hasExpanded)} disabled={!branches.length}/>
    </div>
    <div className="need-grid need-columns">
      {forest.roots.length > 1 ? <Menu label="按主需求浏览" align="left" className="root-menu"
        choices={[
          {label:'全部主需求', selected:!rootId, action:clear},
          ...forest.roots.map(root=>({
            label:root.title, selected:root.id===rootId, action:()=>{
              changeFilter('','','',root.id)
              list.current?.scrollTo({top:0})
            },
          })),
        ]}>
        <span className="truncate" aria-live="polite">{headline}</span><ChevronDown size={13}/>
      </Menu> : <span aria-live="polite">{headline}</span>}
      <div className="need-rest"><span className="need-action">当前进展</span><span className="need-assignee">负责 Worker</span><span className="need-files">变更</span><span className="need-stage">状态</span></div>
    </div>
    <div ref={list} className="need-scroll">
      {items(forest.roots)}
      {(!forest.roots.length || query?.matched.size===0) && <div className="need-empty">{query ? '找不到符合条件的需求' : '在输入框中提出第一条需求'}</div>}
    </div>
  </section>
}

