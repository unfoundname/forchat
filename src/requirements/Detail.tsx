import { ChevronRight, Copy, FileCode2, FolderGit2, GitBranch, ListPlus, MessagesSquare, Network, X } from 'lucide-react'
import { sampleOf } from '../data/sessionSamples'
import { Glyph } from '../shared/Glyph'
import { IconButton } from '../shared/ui'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Stage } from './Tree'
import { runStage, stages, type Need, type FileRef } from './model'
import type { Monitor } from '../dispatch/model'

type Props = {
  node:Need
  track:Monitor['select']
  close:()=>void
  jump:(id:string)=>void
  addChild:()=>void
  openFile:(file:FileRef)=>void
  discuss?:()=>void
  returnToProposal?:()=>void
}
export function RequirementDetail({node,track,close,jump,addChild,openFile,discuss,returnToProposal}:Props) {
  const {worker,run,owner,turn} = node
  const sample = run && sampleOf(run)
  const proposal = turn?.proposal
  const original = proposal?.original || turn?.body || (!node.parentId && sample?.request)
  const acceptance = proposal?.acceptance ?? (!worker?.parent ? run?.acceptance : worker.checks)
  const fileGroups = new Map<string,FileRef>()
  for (const file of node.files) fileGroups.set(JSON.stringify([file.patch.runId,file.branch,file.commit,file.patch.path]),file)
  function actions(element:HTMLElement) {
    const menu:ContextAction[]=[]
    const selection=window.getSelection()
    if(selection?.anchorNode && element.contains(selection.anchorNode) && !selection.isCollapsed) {
      const text=selection.toString()
      menu.push({label:'复制所选文本',icon:Copy,action:()=>copyText(text)})
    }
    const talk=discuss ?? (node.stage==='proposed'?returnToProposal:undefined)
    if(talk)menu.push({label:node.stage==='proposed'?'回到会话确认':'打开会话',icon:MessagesSquare,action:talk})
    if(run&&worker)menu.push({label:'在拓扑中定位',icon:Network,action:()=>track(run,worker.id)})
    menu.push({label:'添加子需求',icon:ListPlus,action:addChild})
    if(original)menu.push({label:'复制用户原话',icon:Copy,action:()=>copyText(original),separator:true})
    if(worker)menu.push({label:'复制下发需求',icon:Copy,action:()=>copyText(worker.instruction),separator:!original})
    if(acceptance?.length)menu.push({label:'复制验收条件',icon:Copy,action:()=>copyText(acceptance.join('\n'))})
    return menu
  }
  return <article className={'need-card' + (discuss ? '' : ' inline-content')} aria-label="需求详情"
    onContextMenu={event=>menuFor(event,actions(event.currentTarget))}>
    {discuss && <header><h2>需求详情</h2><IconButton icon={X} label="关闭需求详情" onClick={close}/></header>}
    <div className="need-body">
      {node.ancestors.length>0 && <div className="need-path">
        {node.ancestors.map(p => <button key={p.id} onClick={() => jump(p.id)}>
          <span className="truncate">{p.title}</span><ChevronRight size={13}/>
        </button>)}
      </div>}
      {discuss && <h3>{node.title}</h3>}
      {(worker || discuss) && <div className="need-meta">{worker && <><Glyph glyph={worker.glyph}/><span>{worker.name}</span></>}
        {discuss && <Stage node={node}/>}
      </div>}
      {worker && <p className="current-action">{worker.action}</p>}
      {original && <>
        <h4>用户原话</h4>
        {turn?.reference && <small>{turn.reference}</small>}
        <p className="need-verbatim">{original}</p>
        {sample?.clarification && <p>{sample.clarification.answer}</p>}
      </>}
      {proposal?.requirements && proposal.requirements !== original && <>
        <h4>{proposal.status==='proposed'?'拟执行要求':'已确认的执行要求'}</h4>
        <p className="need-verbatim">{proposal.requirements}</p>
      </>}
      {!!acceptance?.length && <>
        <h4>验收条件</h4>
        <ul className="need-acceptance">{acceptance.map((item,i) => <li key={i}>{item}</li>)}</ul>
      </>}
      {worker && <>
        <h4>{worker.parent ? '下发需求原文' : 'Session 下发给' + run?.workflow + '工作流的原文'}</h4>
        <p className="need-verbatim">{worker.instruction}</p>
        {run?.workflowVersion && <small>工作流版本 v{run.workflowVersion}</small>}
      </>}
      {!!node.attempts?.length && <section className="need-attempts">
        <h4>此前的运行</h4>
        {node.attempts.map((item,i) => <button key={item.id} onClick={() => track(item,item.workers.find(w=>!w.parent)?.id)}>
          <Network size={15}/><span className="truncate">第 {i+1} 次运行　{item.workflow}</span>
          <small>{stages[runStage(item)]}</small><ChevronRight size={13}/>
        </button>)}
      </section>}
      <div className="need-links">
        {node.stage==='proposed'&&returnToProposal&&<button onClick={returnToProposal}><MessagesSquare size={15}/>回到会话确认</button>}
        {discuss && <button onClick={discuss} title={'返回会话 ' + owner.title}><MessagesSquare size={15}/>
          <span className="truncate">{node.stage==='proposed'?'回到会话确认':owner.title}</span><ChevronRight size={13}/></button>}
        {worker && run && <button onClick={() => track(run,worker.id)}><Network size={15}/>在拓扑中定位</button>}
        <button onClick={addChild}><ListPlus size={16}/>添加子需求</button>
      </div>
      {fileGroups.size>0 && <div className="need-history">
        <h4><FolderGit2 size={15}/>相关变更 {fileGroups.size}{node.children.length>0 ? '（含子需求）' : ''}</h4>
        {[...fileGroups].map(([key,f]) => <button key={key} onClick={() => openFile(f)}
          onContextMenu={e=>menuFor(e,[
            {label:'查看文件差异',icon:FileCode2,action:()=>openFile(f)},
            {label:'复制文件路径',icon:Copy,action:()=>copyText(f.patch.path)},
            {label:'复制分支名称',icon:GitBranch,action:()=>copyText(f.branch)},
            ...(f.commit?[{label:'复制提交哈希',icon:Copy,action:()=>copyText(f.commit!)}]:[]),
          ])}
          title={f.patch.path}>
          <FileCode2 size={16}/><span className="truncate">{f.patch.path}</span>
          <small>{f.commit ?? '未提交'}</small>
          <span className="revision-label"><GitBranch size={12}/>{f.branch}{f.title && <span className="truncate">{f.title}</span>}</span>
        </button>)}
      </div>}
    </div>
  </article>
}

