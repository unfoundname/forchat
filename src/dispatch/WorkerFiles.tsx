import { ChevronRight, Copy, FileDiff, GitBranch, Network } from 'lucide-react'
import { copyText, menuFor } from '../shared/context'
import type { Worker } from '../data/runs'
import type { Repository } from '../data/repositories'
import { FileList } from '../files/FileList'
import type { FileItem } from '../files/files'
import { fileName, repositoryFor } from '../project/changes'
import { useRepository } from '../project/useRepository'
import { useForest } from '../requirements/model'
import type { ConversationStore } from '../session/model'
import type { Monitor } from './model'

type Context = { worker: Worker; monitor: Monitor; store: ConversationStore }
type Props = Context & { files: FileItem[]; openFile: (file: FileItem) => void }

function RelatedChanges({ worker, monitor, store, source }: Context & { source: Repository }) {
  // Resolve revisions against the same local commits and requirement tree as the project view.
  const { repo } = useRepository(source, {id:source.id})
  const forest = useForest(store, repo, store.forRun(monitor.run))
  const changes = forest.forWorker(monitor.run.id,worker.id)?.files.filter(f => f.patch.runId === monitor.run.id) ?? []
  if (!changes.length) return null
  const includesChildren = changes.some(f => f.patch.workerId !== worker.id)
  return <section aria-label="Git 变更">
    <h4>Git 变更<small>{changes.length}{includesChildren && '，含子需求'}</small></h4>
    {changes.map(({ patch, branch, commit, title }) => {
      const author = monitor.run.workers.find(w => w.id === patch.workerId)
      const open=()=>monitor.browse({id:repo.id, section:'git', branch, commit, file:patch.path})
      return <button key={[branch, commit, patch.path].join('|')} className="worker-patch"
        title={[patch.path, title].filter(Boolean).join('\n')}
        onClick={open} onContextMenu={e=>menuFor(e,[
          {label:'查看文件差异',icon:FileDiff,action:open},
          ...(author && author.id!==worker.id ? [{label:'查看来源 Worker',icon:Network,action:()=>monitor.inspect(author.id)}]:[]),
          {label:'查看分支',icon:GitBranch,action:()=>monitor.openProject(repo.project,branch)},
          {label:'复制文件路径',icon:Copy,action:()=>copyText(patch.path),separator:true},
          ...(commit?[{label:'复制提交哈希',icon:Copy,action:()=>copyText(commit)}]:[]),
        ])}>
        <FileDiff size={17}/>
        <span className="worker-patch-copy">
          <span className="truncate">{fileName(patch.path)}</span>
          <small><GitBranch size={12}/><span className="truncate">{branch}</span>
            {includesChildren && author && <span className="truncate">{author.name}</span>}
          </small>
        </span>
        <small>{commit ?? '未提交'}</small>
        <ChevronRight size={14}/>
      </button>
    })}
  </section>
}

export function WorkerFiles({ worker, monitor, store, files, openFile }: Props) {
  const {run}=monitor
  const source = repositoryFor(run.project, store.repositories)
  const simulated=run.submittedAt!=null
  const parent=run.workers.find(w=>w.id===worker.parent)
  const uploads=files.filter(f=>f.origin==='user')
  const cited=uploads.filter(f=>f.messageId && run.source && f.messageId!==run.source.messageId)
  const briefs=files.filter(f=>f.resource==='brief')
  const reports=files.filter(f=>f.origin==='worker')
  const delivered=files.filter(f=>f.resource==='delivery-files')
  return <div className="worker-files">
    {(uploads.length>0 || !!run.source?.attachmentIds.length) && <section aria-label="用户附件">
      <h4>用户附件<small>{uploads.length}</small></h4>
      {uploads.length ? <>
        {cited.length>0 && <p className="worker-source">{cited.length} 个文件引用自此前的消息</p>}
        <FileList files={uploads} open={openFile}/>
      </> : <p className="mod-muted">本实例未收到用户附件</p>}
    </section>}
    {briefs.length > 0 && <section aria-label="Agent 下发">
      <h4>Agent 下发<small>来自{parent?.name ?? ' Session'}</small></h4>
      <FileList files={briefs} open={openFile}/>
    </section>}
    <section aria-label={simulated?'Worker 执行记录':'Worker 产出'}>
      <h4>{simulated?'执行记录':'Worker 产出'}
        <small>{simulated?'本地预演':reports.length}</small>
        {reports[0]?.delivery && simulated && <small>第 {reports[0].delivery} 轮</small>}
      </h4>
      {reports.length ? <FileList files={reports} open={openFile}/> :
        <p className="mod-muted">{simulated ? '还没有生成执行报告' : worker.state==='done'?'没有关联的交付文件':'暂未交付文件'}</p>}
    </section>
    {delivered.length>0 && <section aria-label="交付文件">
      <h4>交付文件<small>{simulated?'预演说明':'最终交付'}</small></h4>
      <FileList files={delivered} open={openFile}/>
    </section>}
    {!!source?.branches.length && <RelatedChanges worker={worker} monitor={monitor} store={store} source={source}/>}
  </div>
}
