import {useEffect,useState,type FormEvent} from 'react'
import {Dialog} from '../shared/ui'
import {sourceFolder} from './records/repositoryPaths'
import type {HostProject,HostSession} from './types'
import {post,errorText,segment} from './api'

export type Target={project:HostProject;session?:HostSession}
export type NavigationAction=Target&{action:'rename'|'archive'|'pin'|'unpin'|'restore'}

export function archives(projects:HostProject[]) {
  const list:Target[]=[]
  for(const project of projects) {
    if(project.archived)list.push({project})
    else for(const session of project.sessions)if(session.archived&&!session.archiveOnly)list.push({project,session})
  }
  return list
}

export function ManageNavigation({request,dismiss,done}:{
  request:NavigationAction;dismiss:()=>void;done:()=>void
}) {
  const {project,session,action}=request
  const [name,rename]=useState(session?.title??project.name)
  const [pending,set]=useState(false)
  const [error,warn]=useState('')
  const projectSettings=action==='rename'&&!session
  const [directory,showDirectory]=useState(project.sourceBound?'正在读取…':'尚未关联')
  useEffect(()=>{
    if(!projectSettings||!project.sourceBound)return
    const controller=new AbortController()
    sourceFolder(project,controller.signal).then(showDirectory).catch(e=>{
      if(!controller.signal.aborted)showDirectory(errorText(e))
    })
    return ()=>controller.abort()
  },[projectSettings,project])
  const subject=session?'会话':'项目'
  const verb={rename:'编辑',archive:'归档',restore:'恢复',pin:'置顶',unpin:'取消置顶'}[action]
  async function submit(event:FormEvent) {
    event.preventDefault()
    if(pending||action==='rename'&&!name.trim())return
    warn('');set(true)
    try{
      const path=session?'/sessions/'+segment(session.id):'/projects/'+segment(project.id)
      const extra=action!=='rename'?{}:session?{title:name.trim()}:{name:name.trim()}
      const result=await post(path+'/navigation',{action,...extra})
      const accepted=session?result.saved===true:result.id===project.id&&(
        action==='rename'?result.name===name.trim():
        action==='pin'||action==='unpin'?result.pinned===(action==='pin'):result.archived===(action==='archive'))
      if(!accepted)throw Error('服务器未确认本次操作，请核对项目或会话。')
      done()
    }catch(e){warn(errorText(e))}
    finally{set(false)}
  }
  return <Dialog label={projectSettings?'本地项目设置':verb+subject} className="fc-folder" dismiss={dismiss}>
    <form onSubmit={submit}>
      {action==='rename'?<label>{subject}名称<input value={name} required maxLength={session?120:50}
        onChange={e=>rename(e.target.value)}/></label>:<p>{verb}「{session?.title??project.name}」</p>}
      {projectSettings&&<p className="fc-directory">项目文件夹<span>{directory}</span></p>}
      {action==='archive'&&<p>保留文件、对话和运行记录。可在设置中的“已归档”恢复。</p>}
      {action==='archive'&&project.activeRunId&&<p>项目仍有运行，归档不会停止当前执行。</p>}
      {action==='archive'&&!session&&!!project.raw.remoteActivity&&<p>归档会关闭本机接收，结束桌面协助并停止本机托管的应用。</p>}
      {error&&<p role="alert">{error}</p>}
      <footer><button className="mod-button" type="button" disabled={pending} onClick={dismiss}>取消</button>
        <button className="mod-button primary" disabled={pending||action==='rename'&&!name.trim()} type="submit">
          {pending?'正在保存…':action==='rename'?'保存':verb}</button></footer>
    </form>
  </Dialog>
}
