import { useLayoutEffect, useRef, useState } from 'react'
import { Copy, FileText, GitBranch, GitCommitHorizontal, History } from 'lucide-react'
import type { Branch, Commit, Repository } from '../data/repositories'
import { Menu } from '../shared/ui'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import './branches.css'

type Props = {
  repo: Repository
  active: Branch
  selected?: Commit
  choose: (branch:Branch, commit?:Commit) => void
}

const at = (from:number, to:number, count:number, index:number) =>
  count === 1 ? to : from + (to-from)*index/(count-1)

// Preserve recent commits and the branch tips. A single history button represents
// the older end of any lane that would otherwise have overlapping hit targets.
function markers(commits:Commit[], start:number, end:number, pitch:number) {
  if (!commits.length) return []
  const slots = Math.min(commits.length, Math.max(1, Math.floor((end-start)/pitch)+1))
  return Array.from({length:slots}, (_,i) => ({
    x:at(end,start,slots,i),
    entries:i === slots-1 ? commits.slice(i) : [commits[i]],
  }))
}

function layout(repo:Repository,width:number) {
  const main = repo.branches.find(b => b.name === 'main') ?? repo.branches[0]
  const pitch = width < 275 ? 21 : 28
  const left = pitch/2
  const right = width - left
  const mainTip = main.commits[0]
  const baseIndex = (branch:Branch) => main.commits.findIndex(c => c.hash === branch.base)
  const forks = repo.branches.filter(b => b !== main).sort((a,b) => baseIndex(a) - baseIndex(b))
  const branches = forks.length ? [forks[0],main,...forks.slice(1)] : [main]
  const forkLimit = left + (right-left)*.45
  const forksFromTip = forks.some(b => b.base === mainTip?.hash)
  const tipX = forksFromTip ? forkLimit : right
  const parents = markers(main.commits.slice(forksFromTip ? 0 : 1),left,forkLimit,pitch)
  const trunk = mainTip && !forksFromTip ? [{x:tipX, entries:[mainTip]}, ...parents] : parents
  const trunkY = 50 + branches.indexOf(main)*100
  return branches.map((branch,row) => {
    const y = 50 + row*100
    if (branch === main) {
      return {branch,y,points:trunk,d:`M${trunk.at(-1)?.x ?? left} ${y} H${tipX}`}
    }
    const base = trunk.find(point => point.entries.some(c => c.hash === branch.base))?.x ?? left
    const start = base + (right-base)*.35
    const mid = (base+start)/2
    const d = `M${base} ${trunkY} C ${mid} ${trunkY} ${mid} ${y} ${start} ${y} H${right}`
    return {branch,y,points:markers(branch.commits,start,right,pitch),d}
  })
}

export function Branches({repo,active,selected,choose}: Props) {
  const [preview, setPreview] = useState<Commit>()
  const rails = useRef<HTMLDivElement>(null)
  const [width,setWidth] = useState(420)
  useLayoutEffect(() => {
    const element = rails.current!
    const measure = () => { if (element.clientWidth) setWidth(element.clientWidth) }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  },[])
  const lanes = layout(repo,width)
  function open(branch:Branch,commit?:Commit) {
    setPreview(undefined)
    choose(branch,commit)
  }
  function commitActions(branch:Branch, commit:Commit):ContextAction[] {
    return [
      {label:'查看提交文件',icon:GitCommitHorizontal,action:()=>open(branch,commit)},
      {label:'查看所在分支',icon:GitBranch,action:()=>open(branch)},
      {label:'复制提交哈希',icon:Copy,separator:true,action:()=>copyText(commit.hash)},
      {label:'复制提交说明',icon:FileText,action:()=>copyText(commit.title)},
    ]
  }
  return <div className="branch-map" style={{gridTemplateRows:`repeat(${lanes.length}, 1fr)`}}>
    <div ref={rails} className="branch-rails" data-compact={width < 275} style={{gridRow:'1 / -1'}}>
      <svg viewBox={`0 0 ${width} ${lanes.length * 100}`} preserveAspectRatio="none" aria-hidden="true">
        {lanes.map(({branch,d}) =>
          <path key={branch.name} d={d} fill="none"
            vectorEffect="non-scaling-stroke" className={branch === active ? 'focus-rail' : ''}/>)}
      </svg>
      {lanes.map(({branch,y,points}) => points.map(({x,entries},j) => {
        const style = { left:x/width*100+'%', top:y/lanes.length+'%' }
        if (entries.length > 1) return <div key={branch.name} style={style} className="past-commits"
          onContextMenu={event=>menuFor(event,[
            {label:'查看所在分支',icon:GitBranch,action:()=>open(branch)},
            {label:'查看最早提交',icon:History,action:()=>open(branch,entries.at(-1))},
            {label:'复制分支名',icon:Copy,separator:true,action:()=>copyText(branch.name)},
          ])}>
          <Menu label={`较早提交 ${branch.name}（${entries.length}）`} align="left"
            className={entries.some(c => c === selected) ? 'has-selected' : ''}
            choices={entries.map(c => ({
              label:c.hash + '  ' + c.title,
              selected:selected === c,
              action:() => open(branch,c),
            }))}><History size={15}/></Menu>
        </div>
        const commit = entries[0]
        return <button key={commit.hash} className={'sha-node' + (branch === active ? ' on-rail' : '') + (!j ? ' tip' : '')}
          aria-pressed={selected === commit}
          style={style}
          onMouseEnter={() => setPreview(commit)} onMouseLeave={() => setPreview(undefined)}
          onFocus={() => setPreview(commit)} onBlur={() => setPreview(undefined)}
          aria-label={'查看提交 ' + commit.hash + ' ' + commit.title}
          title={commit.hash + '  ' + commit.title}
          onContextMenu={event=>menuFor(event,commitActions(branch,commit))}
          onClick={() => open(branch,commit)}><span/></button>
      }))}
    </div>
    {lanes.map(({branch}) => {
      const showing = [preview,selected].find(c => c && branch.commits.includes(c)) ?? branch.commits[0]
      return <button key={branch.name} className="branch-label" aria-pressed={branch === active}
        title={[branch.name,showing?.title,showing?.hash,showing?.time].filter(Boolean).join('  ')}
        aria-label={'查看分支 ' + branch.name} onClick={() => open(branch)}
        onContextMenu={event=>menuFor(event,[
          {label:'查看分支',icon:GitBranch,action:()=>open(branch)},
          {label:'查看最新提交',icon:GitCommitHorizontal,disabled:!branch.commits.length,action:()=>open(branch,branch.commits[0])},
          {label:'复制分支名',icon:Copy,separator:true,action:()=>copyText(branch.name)},
        ])}>
        <span className="branch-name"><GitBranch size={15}/><span className="truncate">{branch.name}</span></span>
        <span className="branch-latest truncate">{showing?.title}</span>
        <span className="branch-hash">{showing?.hash}</span>
        <time>{showing?.time}</time>
      </button>
    })}
  </div>
}

