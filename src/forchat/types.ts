import type {BrowserAPI} from './browser/BrowserDocument'
import type {ElementReference} from '../files/elementProbe'
import type {FileReveal} from '../files/fileAnchors'
import type {WindowControls} from '../shell/Desktop'

export type Raw=Record<string,unknown>
export interface HostSession {
  archiveOnly?:true
  id:string;projectId:string;title:string;workflowId:string|null;runIds:string[];archived:boolean;raw:Raw
}
export interface HostRun {
  id:string;projectId:string;title:string;task:string;status:string;workflowId:string|null
  sessionId?:string;sourceSessionId?:string;sourceMessageId?:string;order:number;raw:Raw
}
export interface HostProject {
  capabilities?:Raw
  id:string;name:string;sourceBound:boolean;activeRunId?:string;acceptedRunId?:string
  archived:boolean;sessions:HostSession[];runs:HostRun[];raw:Raw
}
export interface HostWorkflow {id:string;name:string;enabled:boolean;raw:Raw}
export interface Inventory {projects:HostProject[];workflows:HostWorkflow[];raw:Raw}
export type RunView='graph'|'delivery'
export type ParentWork={runId:string;workerId:string;delivery:number}
export type ViewRun=(runId:string,view?:RunView)=>void
export type HostFile={id:string;url:string;title:string;blob?:Blob;sha256?:string;runId?:string;reveal?:FileReveal}
export interface ChatProps {
  openFile:(file:HostFile)=>void;focusMessageId?:string
  project:HostProject;session:HostSession;workflows:HostWorkflow[]
  openRun:ViewRun;refresh:()=>void;active:boolean;openProject:()=>void
  toggleWorkspace:()=>void;workspaceOpen:boolean
  citation?:{runId:string;text:string;token:string;parentWork?:ParentWork;element?:ElementReference};consumeCitation:()=>void
}
export interface GraphProps {
  run:HostRun;project:HostProject;active:boolean;refresh:()=>void;openRun:ViewRun
  discuss:()=>void;onGraph?:(runId:string,graph:Raw)=>void
  extendWork?:(parent:ParentWork,task:string)=>void
}
export interface DeliveryProps {
  project:HostProject;run?:HostRun;active:boolean;openRun:ViewRun;refresh:()=>void
  graph?:Raw;feedback:(runId:string,text:string,element?:ElementReference)=>void
  openFile:(file:HostFile)=>void
}
declare global {
  interface Window { forchat?:{
    isElectron:boolean;windowControls?:WindowControls;browser?:BrowserAPI
    chooseProjectFolder:()=>Promise<string|null>;openProjectFolder:(projectId:string)=>Promise<void>
    chooseSSHFile?:(purpose:'identityFile'|'knownHostsFile')=>Promise<string|null>
  } }
}
