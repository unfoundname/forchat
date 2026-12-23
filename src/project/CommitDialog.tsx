import { useState } from 'react'
import { FileCode2, FileText, GitBranch, Search, Square, SquareCheck, X } from 'lucide-react'
import type { Branch } from '../data/repositories'
import { Dialog, IconButton } from '../shared/ui'
import { compareFile, directory, fileName, totals } from './changes'
import { Counts } from './Diff'
import { searchPatches } from './useRepository'

export function CommitDialog({branch,close,save}:{
  branch:Branch; close:()=>void; save:(title:string, paths:string[])=>void
}) {
  const [title,setTitle] = useState('')
  const [query,setQuery] = useState('')
  const [paths,setPaths] = useState(() => branch.changes.map(p => p.path))
  const selected = branch.changes.filter(p => paths.includes(p.path))
  const {normalized,matchesPatch} = searchPatches(query)
  const matching = branch.changes.filter(p => matchesPatch(p))
  const all = selected.length === branch.changes.length
  function toggle(path:string) {
    setPaths(paths.includes(path) ? paths.filter(p => p !== path) : [...paths,path])
  }
  return <Dialog label="提交变更" dismiss={close} className="commit-dialog">
    <form onSubmit={event => {
      event.preventDefault()
      if (paths.length && title.trim()) save(title.trim(),paths)
    }}>
      <div className="commit-target"><GitBranch size={15}/>{branch.name}</div>
      <input placeholder="简要说明这次修改" aria-label="提交说明" maxLength={100} value={title}
        onChange={event => setTitle(event.target.value)}/>
      {branch.changes.length > 8 && <div className="batch-search">
        <Search size={15}/>
        <input type="text" value={query} aria-label="筛选待提交文件"
          placeholder="按文件、需求或 Worker 筛选" onChange={event => setQuery(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') event.preventDefault() }}/>
        {query && <IconButton type="button" size={15} label="清空文件筛选" icon={X} onClick={() => setQuery('')}/>}
      </div>}
      <div className="selection-toolbar">
        {normalized ? <button type="button" disabled={!matching.length}
          onClick={() => setPaths(matching.map(p => p.path))}>只选匹配项</button>
          : <button type="button" onClick={() => setPaths(all ? [] : branch.changes.map(p => p.path))}>
            {all ? '取消全选' : '全选'}
          </button>}
        <span>已选 {selected.length} 个文件</span>
        <span className="spacer"/>
        <Counts {...totals(selected)}/>
      </div>
      <div className="batch-files">
        {!matching.length && <p>没有匹配的变更</p>}
        {matching.map(p => {
          const checked = paths.includes(p.path)
          const Control = checked ? SquareCheck : Square
          const Icon = p.path.endsWith('.md') ? FileText : FileCode2
          return <button key={p.path} type="button" role="checkbox" aria-checked={checked} className="file-choice"
            title={p.path} onClick={() => toggle(p.path)}>
            <Control size={16}/><Icon size={15}/>
            <span className="batch-path">
              {directory(p.path) && <span className="truncate">{directory(p.path)}/</span>}
              <span className="truncate">{fileName(p.path)}</span>
            </span>
            <span className="spacer"/><Counts {...compareFile(p)}/>
          </button>
        })}
      </div>
      <div className="commit-actions">
        <span>仅保存在当前浏览器</span><div className="spacer"/>
        <button className="start-session" disabled={!title.trim() || !paths.length}>模拟提交</button>
      </div>
    </form>
  </Dialog>
}

