import { useRef, useState } from 'react'
import { FolderPlus, FolderOpen, X } from 'lucide-react'
import type { Repository } from '../data/repositories'
import type { ConversationStore } from '../session/model'
import { IconButton } from '../shared/ui'
import {
  chooseNativeFolder, connectFolder, fileError, identifyFolder, localRepository,
  snapshotFolder, supportedPicker, type SelectedFolder,
} from './local'
import './files.css'

type Props = {
  store: ConversationStore
  open:(sessionId:string)=>void
  text?: string
} & (
  | {reconnect?:never; connected?:never}
  | {reconnect:Repository; connected:()=>void}
)
type Choice = {folder:SelectedFolder; options:Repository[]}

export function FolderPicker({store,text,open,reconnect,connected}:Props) {
  const [busy,setBusy] = useState(false)
  const [failure,setFailure] = useState('')
  const [pending,setPending] = useState<Choice>()
  const input = useRef<HTMLInputElement>(null)
  const label = reconnect ? '重新关联文件夹' : '打开项目文件夹'

  function reset() {
    setFailure('')
    setPending(undefined)
  }
  function attach(folder:SelectedFolder,repo:Repository) {
    connectFolder(repo,folder)
    reset()
    if (reconnect?.id === repo.id) connected?.()
    else {
      const session = store.list.find(s=>s.projectId === repo.id)
      open(session?.id ?? store.create(repo.project))
    }
  }
  function create(folder:SelectedFolder) {
    const repo = localRepository(folder,store.repositories)
    const sessionId = store.createProject(repo)
    connectFolder(repo,folder)
    reset()
    open(sessionId)
  }

  async function choose(folder:SelectedFolder, action?:Repository | 'new') {
    const {existing,ambiguous} = await identifyFolder(folder,store.repositories)
    if (existing) {
      if (reconnect && existing.id !== reconnect.id) {
        setFailure('此文件夹已关联到项目「' + existing.project + '」。请从侧栏打开该项目。')
      } else attach(folder,existing)
      return
    }
    if (action==='new') return create(folder)
    // Recheck a pending choice: a different picker may have changed a binding.
    const target = ambiguous.find(repo=>repo.id === action?.id)
    if (target) return attach(folder,target)
    if (ambiguous.length || reconnect) setPending({folder,options:ambiguous})
    else create(folder)
  }

  async function select(files?:FileList,action?:Repository | 'new') {
    const previous = action && pending?.folder
    reset()
    if (!previous && !files && !supportedPicker()) {
      input.current?.click()
      return
    }
    setBusy(true)
    try {
      const folder = previous || (files ? snapshotFolder(files) : await chooseNativeFolder())
      await choose(folder,action)
    } catch (error) {
      if ((error as Error)?.name !== 'AbortError') setFailure(fileError(error))
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
    }
  }

  return <>
    <input hidden type="file" multiple aria-label="选择本地项目目录"
      ref={node=>{ input.current = node; if (node) node.webkitdirectory = true }}
      onChange={e=>{ if (e.target.files) void select(e.target.files) }}/>
    {text ? <button className="project-picker" aria-label={reconnect?text:label} title={label} disabled={busy} onClick={()=>void select()}>
      <FolderOpen size={16}/>{text}
    </button> : <IconButton icon={FolderPlus} label={label} size={16}
      disabled={busy} onClick={()=>void select()}/>}
    {(failure || pending) && <div className="folder-choice" role="group" aria-label="文件夹关联">
      <div className="folder-notice">
        <p role={failure?'alert':'status'}>{failure || (pending?.options.length ?
          '已有同名项目。浏览器无法确认「' + pending.folder.name + '」是否为原目录，请选择关联方式。' :
          '所选文件夹与原目录不同，已保留原项目「' + reconnect?.project + '」的关联。')}</p>
        <IconButton label="关闭文件夹提示" icon={X} size={15} onClick={reset}/>
      </div>
      <div className="pick-choices">
        <button onClick={()=>void select()}>重新选择</button>
        {failure && supportedPicker() && <button onClick={()=>{
          reset()
          input.current?.click()
        }}>使用兼容方式选择</button>}
        {pending?.options.map(repo=><button key={repo.id} onClick={()=>void select(undefined,repo)}>
          关联到「{repo.project}」
        </button>)}
        {pending && <button onClick={()=>void select(undefined,'new')}>作为新项目打开</button>}
      </div>
    </div>}
  </>
}


