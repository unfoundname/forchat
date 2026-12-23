import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Copy, History, Network } from 'lucide-react'
import { Menu } from '../../shared/ui'
import { copyText, menuFor } from '../../shared/context'
import { Workspace } from '../../workspace/Workspace'
import { workflowViews, type WorkflowView } from '../../workspace/tools'
import { DesignCanvas } from '../../studio/DesignCanvas'
import type { HostWorkflow } from '../types'
import { design, safeName, stateOf, version } from './model'
import {segment} from '../api'
import {useRecordSync} from '../records/useRecordSync'
import type {Performance} from '../observations/records'
import { WorkerDetails, WorkerLibrary } from './WorkerDetails'
import { DefinitionDiff } from './DefinitionDiff'
import { Evaluations } from './Evaluations'
import { EnableDraft } from './Revision'
import { CreateWorkflow } from './WorkflowActions'
import '../../workspace/modules.css'
import '../../studio/studio.css'
import './workflows.css'

type Props={
  workflows:HostWorkflow[]
  diagnostics?:boolean
  openRun?:(id:string)=>void
  workflowId?:string
  view?:string
  select:(id:string,view?:string)=>void
  sync:()=>void
}

function Compare({workflows,workflow}:{workflows:HostWorkflow[];workflow:HostWorkflow}) {
  const [evaluating,set]=useState(false)
  return <>
    <div className="mod-rail">
      <div role="group" aria-label="分析视角" className="switcher">
        <button aria-pressed={!evaluating} onClick={()=>set(false)}>版本差异</button>
        <button aria-pressed={evaluating} onClick={()=>set(true)}>评测记录</button>
      </div>
    </div>
    {evaluating?<Evaluations workflow={workflow}/>:<DefinitionDiff workflows={workflows} workflow={workflow}/>}
  </>
}

export function LiveWorkflows(props:Props) {
  const {workflowId}=props
  const workflows=props.workflows.filter(w=>safeName(w.id))
  const current=workflowId?workflows.find(w=>w.id===workflowId):workflows.find(w=>w.enabled)??workflows[0]
  return <Surface key={current?.id??''} {...props} workflows={workflows} workflow={current}/>
}

function Surface({workflows,workflowId,view,select,workflow,sync,diagnostics,openRun}:Props&{workflow?:HostWorkflow}) {
  const tab:WorkflowView=view==='workers'||view==='compare'?view:'design'
  const [selection,choose]=useState('')
  const [indexing,mark]=useState(false)
  const history=useRecordSync({
    path:workflow?'/workflows/'+segment(workflow.id)+'/performance':'',
    active:!!diagnostics&&!!workflow&&tab==='workers',waitMs:indexing?3000:15000,refreshKey:String(workflow?.raw.version),
    parse:value=>{
      const data=value as Performance
      if(!workflow||data.id!==workflow.id||!data.templates||String(data.version)!==String(workflow.raw.version))
        throw Error('工作流已变化，正在核对历史记录。')
      mark(data.indexing)
      return data
    },
  })
  const model=useMemo(()=>workflow&&design(workflow),[workflow])
  const worker=model?.workers.find(w=>w.id===selection)
  useEffect(()=>{
    if(!worker||tab==='compare')return
    function dismiss(event:KeyboardEvent) {
      if(event.key==='Escape'&&!event.defaultPrevented&&!event.isComposing&&
          !document.querySelector('dialog[open],[role=menu]'))choose('')
    }
    window.addEventListener('keydown',dismiss)
    return ()=>window.removeEventListener('keydown',dismiss)
  },[worker,tab])

  const header=<header className="mod-head wf-header fc-wf-header">
    <h1>工作流</h1>
    {workflows.length>0&&<>
      <ChevronRight size={15} className="wf-crumb"/>
      <Menu label="选择工作流" className="mod-button wf-picker" align="left" filterLabel="搜索工作流"
        choices={workflows.map(item=>({key:item.id,label:item.name+' · '+item.id+' · '+stateOf(item),selected:item===workflow,
          action:()=>select(item.id,tab)}))}>
        <span className="truncate">{workflow?.name??'选择工作流'}</span><ChevronDown size={15}/>
      </Menu>
    </>}
    {workflow&&<>
      <nav className="wf-views" aria-label="工作流功能">
        {(Object.keys(workflowViews) as WorkflowView[]).map(id=>
          <button key={id} aria-current={tab===id?'page':undefined} onClick={()=>select(workflow.id,id)}>{workflowViews[id]}</button>)}
      </nav>
      <span className="spacer"/>
      <span className="mod-muted">{stateOf(workflow)}</span>
    </>}
  </header>
  const compare=()=>workflow&&select(workflow.id,'compare')
  const openWorker=(id:string)=>choose(id===selection?'':id)
  const content=!workflow?<p role="status" className="mod-empty">
      {workflowId?'工作流不在当前服务目录中，请选择其他工作流。':'服务端暂无工作流。'}
    </p>:tab==='compare'?<Compare workflow={workflow} workflows={workflows}/>:
    !model?<p role="alert" className="mod-empty">此工作流的节点或入口不完整，请检查服务端定义。</p>:
      tab==='workers'?<WorkerLibrary workers={model.workers} selected={selection} choose={openWorker} history={diagnostics?history:undefined}/>:<>
        <div className="mod-rail wf-rail">
          <span className="truncate" title={workflow.id}>入口　{model.flow.root}</span>
          {model.flow.maxDepth!=null&&<span>最大深度 {model.flow.maxDepth}</span>}
          <span className="spacer"/>
          {workflow.raw.revisionHistory===true&&<CreateWorkflow current={workflow} open={id=>{sync();select(id,'design')}}/>}
          <EnableDraft workflow={workflow} sync={sync}/>
          <button className="mod-button" aria-label="查看版本差异" onClick={compare}>
            <History size={15}/>{version(workflow.raw)||'版本差异'}
          </button>
        </div>
        <DesignCanvas flow={model.flow} workers={model.workers} capacityText={model.capacityText} selected={selection} onSelect={openWorker} dots
          nodeActions={node=>[
            {label:selection===node.id?'关闭 Worker 详情':'查看节点配置',icon:Network,action:()=>openWorker(node.id)},
            {label:'复制 Worker 名称',icon:Copy,action:()=>copyText(node.name)},
          ]}
          linkActions={(source,target)=>[
            {label:'查看派发者',icon:Network,action:()=>choose(source.id)},
            ...source===target?[]:[{label:'查看被派发者',icon:Network,action:()=>choose(target.id)}],
            {label:'复制派发关系',icon:Copy,action:()=>copyText(source.name+' 派发给 '+target.name)},
          ]}
          canvasActions={[
            {label:'查看版本差异',icon:History,action:compare},
            {label:'复制工作流 ID',icon:Copy,action:()=>copyText(workflow.id)},
          ]}/>
      </>
  return <Workspace header={header} panels={[{id:'workflow',content}]} companion={
    tab!=='compare'&&worker&&workflow?<WorkerDetails key={worker.id} workflow={workflow} worker={worker}
      history={diagnostics&&tab==='workers'?history:undefined} openRun={openRun}
      open={id=>{sync();select(id,'compare')}} close={()=>choose('')}/>:undefined
  }/>
}
