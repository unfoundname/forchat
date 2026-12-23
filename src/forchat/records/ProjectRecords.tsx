import type {HostProject,ViewRun} from '../types'
import {GitHistory} from './GitHistory'
import {Requirements} from './Requirements'
import './projectRecords.css'

export type RecordProps={
  project:HostProject
  active:boolean
  openRun:ViewRun
  openSession:(id:string,messageId?:string)=>void
}

export function ProjectRecords({kind,...props}:RecordProps & {kind:'requirements'|'git'}) {
  return <section className="host-project-records" aria-label={kind==='git'?'项目 Git 历史':'项目需求'}>
    {kind==='git'?<GitHistory key={props.project.id} {...props}/>:<Requirements key={props.project.id} {...props}/>}
  </section>
}
