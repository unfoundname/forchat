import {useRef,useState} from 'react'
import {FolderOpen} from 'lucide-react'
import {Dialog} from '../shared/ui'
import {bindFolder,chooseFolder,createProject,createSession} from './inventory'
import {errorText} from './api'
import type {HostProject} from './types'

export type FolderRequest={path:string;project?:HostProject}
export function FolderDialog({initial,close,done,workflowId}:{
  initial:FolderRequest;close:()=>void;done:(pid:string,sid?:string)=>void;workflowId?:string
}) {
  const existing=initial.project
  const [source,setSource]=useState(initial.path)
  const [name,setName]=useState(existing?.name??initial.path.split(/[\\/]/).filter(Boolean).at(-1)??'')
  const [mode,setMode]=useState<'existing'|'empty'>('existing')
  const [saved,setSaved]=useState<string>()
  const [busy,setBusy]=useState(false)
  const [error,warn]=useState('')
  const lock=useRef(false)
  async function pick() {
    if(busy)return
    try {
      const path=await chooseFolder()
      if(path)setSource(path)
    } catch(error){warn(errorText(error))}
  }
  async function submit() {
    if(lock.current)return
    setBusy(true);lock.current=true;warn('')
    try {
      if(existing) {
        await bindFolder(existing.id,source)
        done(existing.id)
        return
      }
      // A failed session creation must not register the directory twice.
      const id=saved??await createProject(name,source,mode)
      setSaved(id)
      const sid=await createSession({id,name:name.trim()},workflowId)
      done(id,sid)
    } catch(error) {warn(errorText(error))}
    finally {setBusy(false);lock.current=false}
  }
  return <Dialog label={existing?'关联文件夹':'新建项目'} className="fc-folder"
    dismiss={()=>{if(!busy){if(saved)done(saved);else close()}}}>
    <form onSubmit={e=>{e.preventDefault();void submit()}}>
      <label>项目名称<input autoFocus aria-label="项目名称" maxLength={50} value={name}
        readOnly={!!existing||!!saved||busy} onChange={e=>setName(e.target.value)}/></label>
      <label>工作目录<input aria-label="工作目录" value={source} readOnly title={source}/>
        <button type="button" className="icon-button" aria-label="重新选择目录" disabled={busy||!!saved}
          onClick={pick}><FolderOpen size={16}/></button></label>
      {!existing&&<div role="group" aria-label="目录内容" className="switcher">
        <button type="button" disabled={busy||!!saved} aria-pressed={mode==='existing'} onClick={()=>setMode('existing')}>使用已有内容</button>
        <button type="button" disabled={busy||!!saved} aria-pressed={mode==='empty'} onClick={()=>setMode('empty')}>从空目录开始</button>
      </div>}
      {saved&&error&&<p>项目已创建，会话还没有打开。</p>}
      {error&&<p role="alert">{error}</p>}
      <footer><button type="button" className="mod-button" disabled={busy} onClick={()=>saved?done(saved):close()}>{saved?'返回项目':'取消'}</button>
        <button type="submit" className="mod-button primary" disabled={!name.trim()||!source||busy}>
          {busy?'正在处理…':existing?'关联文件夹':saved?'重试新建会话':'创建并打开'}</button>
      </footer>
    </form>
  </Dialog>
}
