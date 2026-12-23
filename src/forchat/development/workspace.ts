import {useEffect,useRef,useState} from 'react'
import {errorText,get,post,segment,servicePath} from '../api'
import type {HostProject} from '../types'

export type WorkerSpace=Omit<WorkerTerminal,'control'>&{
  kind:'worktree'|'shared'|'snapshot';directory:string;lastFile?:string;terminal?:string;generation?:number
  archived?:boolean;control:WorkerTerminal['control'];canWrite:boolean;canTakeOver:boolean;current:boolean
}
export function workerSpaces(project:HostProject):WorkerSpace[]{
  const rows=project.raw.workerSpaces
  return project.capabilities?.projectWorkspace&&Array.isArray(rows)?rows:[]
}
export const workspaceURL=(pid:string,space?:WorkerSpace)=>
  '/projects/'+segment(pid)+'/workspace/'+(space?segment(space.id)+'/':'')
export const authority=(space?:WorkerSpace)=>space?{generation:space.generation}:{}
export type Endpoint={host:string;port:number;protocol:'TCP'|'UDP'}
export type Child={name:string;key:string;pid:number;ports:Endpoint[]}
export type LiveService={id:string;owner:string;channel?:string;run?:string;space?:string;source:'terminal'|'background'|'version'|'worker'|'run'
  members:Child[];url?:string;since:number;ageMinutes:number;endsTerminal:boolean;longRunning:boolean;stopping:boolean;error:string}
export type ServiceStatus={services:LiveService[];error:string;longMinutes:number
  recent:{owner:string;ports:number[];at:number;reason:string}[]}
export function serviceStatus(project:HostProject) {
  const status=project.raw.serviceStatus as ServiceStatus|undefined
  if(project.capabilities?.projectWorkspace&&Array.isArray(status?.services))return status
}
export type WorkerTerminal={id:string;name:string;run:string;worker:string;delivery:number
  control:'worker'|'requested'|'operator'|'finished'}
export function workerTerminals(project:HostProject):WorkerTerminal[] {
  const terminals=project.raw.workerTerminals
  return project.capabilities?.projectWorkspace&&Array.isArray(terminals)?terminals:[]
}
export const controlLabel={worker:'Worker 控制中',requested:'等待交接',operator:'你正在接管',finished:'已结束'}
export type Channel={id:string;name:string;terminalLabel?:string;terminalProvider?:string;canInput?:boolean;state:'ready'|'running'|'done'|'failed'|'stopped'|'stopping'
  background:boolean;cwd:string;pid?:number;command:string;generation:number;startedAt?:number;finishedAt?:number
  exitCode?:number;children:Child[];canTakeOver?:boolean;canInterrupt?:boolean;readOnlyReason?:string}&Partial<WorkerTerminal>
export type Line={seq:number;kind:'stdout'|'stderr'|'info'|'command'|'manual';text:string;cwd?:string}
type Snapshot={selected:string;channels:Channel[];lines:Line[];firstSeq:number;history:string[];revision:number;append?:boolean;request?:string
  serviceStatus?:ServiceStatus}
export const online=(row:Channel)=>row.state==='running'||row.state==='stopping'
export const statusName={ready:'就绪',running:'运行中',done:'已完成',failed:'执行失败',stopped:'已停止',stopping:'正在停止'}

export function useConsole(project:string,active:boolean,selection?:string,space?:WorkerSpace) {
  const path=workspaceURL(project,space)
  const [state,set]=useState<Snapshot>()
  const [streamError,issue]=useState('')
  const [error,warn]=useState('')
  const [busy,mark]=useState(false)
  const lock=useRef(false)
  useEffect(()=>{
    if(!active)return
    let stream:EventSource|undefined
    let disposed=false
    const suffix=selection?'?selected='+segment(selection):''
    function connect(){
      stream?.close()
      if(document.hidden||disposed)return
      const source=stream=new EventSource(servicePath(path+'stream'+suffix))
      source.onmessage=event=>{
        if(disposed||source!==stream)return
        try{
          const value=JSON.parse(event.data) as Snapshot
          if(!Array.isArray(value.channels)||!Array.isArray(value.lines)||!value.selected)throw Error()
          set(last=>({...value,request:selection,lines:value.append&&last?.selected===value.selected?
            [...last.lines.filter(l=>l.seq>=value.firstSeq),...value.lines]:value.lines}))
          issue('')
        } catch {issue('终端返回了无效的记录。')}
      }
      source.onerror=()=>{
        if(disposed||source!==stream)return
        issue('正在恢复终端连接…')
        // A rejected event stream has no response body. Read the authoritative error.
        if(source.readyState===EventSource.CLOSED){
          void get<Snapshot>(path+'console'+suffix).then(value=>{
            if(disposed||source!==stream)return
            set({...value,request:selection})
            issue('实时输出已中断，请重新打开此标签。')
          },e=>{if(!disposed&&source===stream)issue(errorText(e))})
        }
      }
    }
    document.addEventListener('visibilitychange',connect)
    connect()
    return ()=>{disposed=true;stream?.close();document.removeEventListener('visibilitychange',connect)}
  },[active,path,selection])
  async function send(data:Record<string,unknown>){
    if(lock.current)return
    lock.current=true;mark(true);warn('')
    try{return await post<Channel>(path+'console',data)}
    catch(e){warn(errorText(e))}
    finally{lock.current=false;mark(false)}
  }
  const rows=state?.request===selection?state?.channels??[]:[]
  const current=rows.find(r=>r.id===state?.selected)
  return {rows,current,send,busy,disconnected:!!streamError,error:streamError||error,warn,
    history:state?.history??[],lines:state?.lines??[],status:state?.serviceStatus}
}
