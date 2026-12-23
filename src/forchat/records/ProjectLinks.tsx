import type {WorkerSpace} from '../development/workspace'
import {createContext,useEffect,useRef,type ReactNode} from 'react'
import {errorText,segment} from '../api'
import {readGraph} from '../graph/useRunGraph'
import {deliveryFiles,resourceFile} from '../delivery/resource'
import type {HostFile,HostProject} from '../types'
import {findReference,type ProjectReference} from './repositoryPaths'

type Origin=string|{baseRunId:string|null}
export const ProjectLinks=createContext<((ref:ProjectReference,origin?:Origin)=>void)|undefined>(undefined)
export const ReferenceRun=createContext<Origin|undefined>(undefined)

// A published file belongs to the originating run, even after the project
// changes. Do not guess by basename or pick the most recent run.
async function published(project:HostProject,path:string,runId:string|undefined,signal:AbortSignal) {
  const run=runId&&project.runs.find(row=>row.id===runId)
  if(!run||!['done','finished','partial','awaiting_acceptance','failed'].includes(run.status)||
     /^(?:[a-z]:)?\//i.test(path))return
  const graph=await readGraph(run.id,undefined,signal)
  if(graph.run_id&&graph.run_id!==run.id)throw Error('交付文件不属于这次运行。')
  if(!graph.delivery)return
  const {report,files}=deliveryFiles(run.id,graph.delivery)
  if(report?.path===path)return resourceFile(report)
  const matches=files.filter(({item})=>item.path===path||item.location===path||item.location==='workspace/'+path)
  if(!matches.length)return
  if(matches.length!==1||!matches[0].resource)throw Error('无法确定本轮的文件版本，请在交付证据中查看。')
  return resourceFile(matches[0].resource)
}

export function ProjectLinkProvider({project,space,openFile,openDirectory,notify,children}:{
  space?:WorkerSpace;project:HostProject;openFile:(file:HostFile,inProject?:boolean)=>void;openDirectory:(parts:string[],inProject?:boolean)=>void
  notify:(message:string)=>void;children:ReactNode
}) {
  const pending=useRef<AbortController|undefined>(undefined)
  useEffect(()=>()=>pending.current?.abort(),[project.id,space?.id])
  async function open({path,position}:ProjectReference,origin?:Origin) {
    pending.current?.abort()
    const controller=new AbortController()
    pending.current=controller
    try {
      const fromAgent=typeof origin==='object'
      if(fromAgent&&origin.baseRunId){
        const version=origin.baseRunId
        if(!/^[a-zA-Z0-9_-]+$/.test(version)||/^(?:[a-z]:)?\//i.test(path))throw Error('请核对该版本下的相对路径。')
        openFile({id:JSON.stringify(['version-source',project.id,version,path]),title:path.split('/').at(-1)!,
          runId:version,url:'/projects/'+segment(project.id)+'/versions/'+segment(version)+'/source-file?path='+encodeURIComponent(path),
          reveal:position?{position,token:crypto.randomUUID()}:undefined})
        return
      }
      const file=fromAgent?undefined:await published(project,path,origin,controller.signal)
      if(controller.signal.aborted)return
      const target=file?{file}:await findReference(project,path,controller.signal,fromAgent?undefined:space)
      if(controller.signal.aborted)return
      if(target.file)openFile(position?{...target.file,reveal:{position,token:crypto.randomUUID()}}:target.file,fromAgent)
      else openDirectory(target.directory,fromAgent)
    } catch(e) {
      if(!controller.signal.aborted)notify(errorText(e))
    }
  }
  return <ProjectLinks.Provider value={open}>{children}</ProjectLinks.Provider>
}
