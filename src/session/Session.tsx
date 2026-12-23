import { SettingsContext } from '../shared/settings'
import { useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import {
  ArrowUp, ChevronRight, Copy, Files, FileText, FolderClosed, GitBranch,
  ListChecks, ListPlus, History, MessageSquare, PanelRightOpen, Search, SquareDashedMousePointer, X,
} from 'lucide-react'
import { type Run } from '../data/runs'
import { sampleOf } from '../data/sessionSamples'
import { isFolderFileCurrent, resolveFolderFile } from '../files/folderAnchors'
import { FileList } from '../files/FileList'
import type { FileItem } from '../files/files'
import { ReferenceLink, clearReference } from './ReferenceLink'
import { destinations } from './Artifact'
import { AgentDock } from './AgentDock'
import { PreviewDesk } from './PreviewDesk'
import { usePreviewTabs } from './previewTabs'
import { menuFor, copyText } from '../shared/context'
import { useAttachments, DraftFiles } from './AttachmentInput'
import { Exchange } from './Exchange'
import { PendingTask } from './TaskRecord'
import { runChoice } from './runtime'
import { groupRuns } from './threadEntries'
import { useThreadReader } from './ThreadReader'
import { SessionFiles } from './SessionFiles'
import type { Draft, EntryFocus, ReferenceOrigin } from './origins'
import type { FileAnchor, FileReveal } from '../files/fileAnchors'
import { usePreference, hasPendingConflict, revealConflict } from '../shared/preferences'
import { IconButton, Menu } from '../shared/ui'
import { Glyph } from '../shared/Glyph'
import { Workspace } from '../workspace/Workspace'
import { cite, repositoryFor, type Review } from '../project/changes'
import { useRepository } from '../project/useRepository'
import { RequirementTree } from '../requirements/Tree'
import { RequirementDetail } from '../requirements/Detail'
import { turnId, useForest, type Need } from '../requirements/model'
import type { Entry } from '../knowledge/entries'
import type { Conversation, ConversationStore, Turn } from './model'
import './session.css'
import './attachments.css'
import './threadReader.css'

type Props = {
  pageId?:string
  floating?:{
    file:FileItem
    selection?:{value:string;anchor?:FileAnchor}
    destination?:React.ReactNode
    consumed:()=>void
    fullConversation:(runId?:string)=>void
    previewFile:(file:FileItem,request?:FileReveal)=>void
    closeFile:(id:string)=>void
    restore:()=>void
  }
  session: Conversation
  store: ConversationStore
  focusId: string
  focusTurnId?:string
  focusEntry?:EntryFocus
  showResult?:boolean
  citation?:Entry
  review?: Review
  initialParent?:string
  consumeParent:()=>void
  openProject:(name:string,branch?:string)=>void
  track: (run:Run, workerId?: string) => void
}

const empty:Turn[]=[]
export function Session({ pageId, floating,session, store, focusId, focusTurnId, focusEntry, showResult, track, review, citation, openProject, initialParent, consumeParent }: Props) {
  const input=useAttachments(session.id)
  const runs=useMemo(()=>{
    const records=new Map(store.records.map(r=>[r.id,r]))
    return session.runIds.flatMap(id=>records.get(id)??[])
  },[session.runIds,store.records])
  const turns=store.inbox[session.id]??empty
  const runById=useMemo(()=>new Map(runs.map(r=>[r.id,r])),[runs])
  const filesById=useMemo(()=>new Map(turns.flatMap(t=>t.attachments??[]).map(f=>[f.id,f])),[turns])
  const prefs=useContext(SettingsContext)
  const initial=runById.get(focusId)??runs.at(-1)
  function resolveFile(id:string) {
    const existing=input.files.find(f=>f.id===id)??filesById.get(id)
    if(existing)return existing
    for(const run of runs){
      const match=store.filesFor(run.id).find(f=>f.id===id)
      if(match)return match
    }
  }
  const preview=usePreviewTabs((pageId??'')+'/'+session.id,runs,initial,review,prefs.showPreview,!!showResult,resolveFile)
  const desk=floating?{...preview,expanded:true,asset:floating.file,file:undefined,current:initial,collapsed:false,
    activeTab:{id:floating.file.id,kind:'file' as const,file:floating.file},viewFile:floating.previewFile,
    removeFile:floating.closeFile,maximize:floating.restore,openRun:floating.fullConversation}:preview
  const {asset,file,current:run,collapsed,picking,pick:setPicking,viewFile:viewAsset}=desk
  const previewId=run?.id
  const branch = file?.branch ?? run?.branch
  const [requirements, setRequirements] = useState(!!initialParent)
  const [listing,setListing] = useState(false)
  const [selected,setSelected] = useState<string|undefined>(initialParent)
  const repo = repositoryFor(session.project,store.repositories)
  const git = useRepository(repo,{id:repo.id})
  const forest = useForest(store,git.repo,session)
  const [draft, setDraft] = usePreference<Draft>(
    'draft.' + session.id, { text:'', reference:'' })
  const composer = useRef<HTMLTextAreaElement>(null)
  function focusInput() {
    if(desk.expanded)desk.showChat(true)
    composer.current?.focus({preventScroll:true})
    requestAnimationFrame(()=>composer.current?.focus({preventScroll:true}))
  }
  const parent = draft.parentId ? forest.byId.get(draft.parentId) : undefined
  const mode = listing ? '文件' : requirements ? '需求' : '对话'
  const memory=(pageId??'')+'/'+session.id
  const reader=useThreadReader({key:memory,turns,runs,previewId,active:mode==='对话'&&!floating,focusEntry,focusTurnId,
    disabled:!!floating||desk.expanded,showOutput,
    show:()=>{setListing(false);setRequirements(false);if(!floating&&desk.expanded)desk.maximize(false)}})
  const {log,focusTurn,jump}=reader
  function showOutput(runId:string,fileId:string) {
    const item=runById.has(runId)&&store.filesFor(runId).find(f=>f.id===fileId)
    if(!item)return input.fail('原运行中的文件已不可用。')
    input.fail('')
    viewAsset(item)
  }
  useEffect(()=>{
    if(focusEntry?.output)showOutput(focusEntry.output.runId,focusEntry.output.fileId)
  },[focusEntry])
  function addUnder(node:Need) {
    setDraft(old=>({...old,parentId:node.id,revise:undefined}))
    setPicking(false)
    composer.current?.focus()
  }
  useEffect(()=>{
    if (!initialParent) return
    const selected = forest.byId.get(initialParent)
    if (selected) addUnder(selected)
    consumeParent()
  },[initialParent])

  useEffect(()=>{
    if (!citation) return
    setDraft(old=>({...old,reference:'知识库 / '+citation.title,referenceText:citation.body,referenceOrigin:undefined,citedAttachmentId:undefined,source:undefined}))
    consumeParent()
    composer.current?.focus()
  },[citation])
  function attachFile(review:Review) {
    const reference = cite(review)
    setDraft(old=>({...old,reference,referenceText:undefined,citedAttachmentId:undefined,source:review.patch.runId,
      referenceOrigin:{kind:'git',runId:review.patch.runId,branch:review.branch,path:review.patch.path,commit:review.commit}}))
    composer.current?.focus()
  }
  useEffect(() => {
    if (review) attachFile(review)
  }, [review])

  useEffect(() => {
    function cancel(e: globalThis.KeyboardEvent) {
      if (e.defaultPrevented || e.key !== 'Escape' || document.querySelector('dialog[open], [role=menu]')) return
      if (picking) setPicking(false)
      else if (desk.expanded) desk.maximize(false)
      else if (listing) setListing(false)
      else if (requirements) setRequirements(false)
    }
    window.addEventListener('keydown', cancel)
    return () => window.removeEventListener('keydown', cancel)
  }, [picking, requirements, listing,desk.expanded])
  useEffect(() => {
    const element=composer.current
    if(!element||CSS.supports('field-sizing','content'))return
    const resize=()=>{
      element.style.height='auto'
      element.style.height=element.scrollHeight+'px'
    }
    resize()
    const observer=new ResizeObserver(resize)
    observer.observe(element.parentElement!)
    return ()=>observer.disconnect()
  }, [draft.text,desk.expanded,desk.chat])

  function revise() {
    if(!run)return
    setDraft(old=>({
      ...(old.referenceOrigin?.kind==='preview'&&old.source!==run.id?clearReference(old):old),
      source:run.id,revise:run.id,parentId:undefined,skipRevision:undefined,
    }))
    setRequirements(false);setListing(false);setPicking(false)
    focusInput()
  }
  function quote(value:string,detail?:string) {
    if (!run) return
    const path=desk.activeTab?.kind==='browser'?desk.activeTab.path:undefined
    setDraft(old=>({ ...old,source:run.id,citedAttachmentId:undefined,referenceText:detail,
      revise:old.revise===run.id?old.revise:undefined,skipRevision:undefined,
      referenceOrigin:{kind:'preview',runId:run.id,path,selector:detail?.split('\n')[1]},
      reference:sampleOf(run).artifactTitle + ' / ' + value }))
    setPicking(false)
    focusInput()
  }
  function quoteFile(f:FileItem,value?:string,anchor?:FileAnchor) {
    if(!isFolderFileCurrent(f))return input.fail('目录关联已更改，请重新打开原文件后引用。')
    setDraft(old=>({...old,source:f.runId,referenceText:value,reference:value?f.name+' / '+value:f.name,
      referenceOrigin:{kind:'file',fileId:f.id,folder:f.folder,runId:f.runId,workerId:f.workerId,...anchor},
      citedAttachmentId:f.origin==='user'&&f.messageId&&!f.localOnly?f.id:undefined}))
    setPicking(false)
    focusInput()
  }
  useEffect(()=>{
    if(!floating?.selection)return
    if(floating.selection.value)quoteFile(floating.file,floating.selection.value,floating.selection.anchor)
    else focusInput()
    floating.consumed()
  },[floating?.selection])
  const lookup=useRef(0)
  useEffect(()=>()=>{lookup.current++},[session.id,desk.active,desk.collapsed,desk.expanded,floating?.file.id])
  async function locate(origin:ReferenceOrigin,text?:string) {
    const request=++lookup.current
    input.fail('')
    if(origin.kind==='message') {
      if(floating)return floating.fullConversation()
      if(desk.expanded)desk.maximize(false)
      jump({key:origin.key,term:text,offset:origin.offset})
      return
    }
    if(origin.kind==='file') {
      const {fileId,runId,workerId,offset,page,selector}=origin
      if(origin.folder) {
        try {
          const owner=store.repositories.find(r=>r.id===session.projectId)
          const target=await resolveFolderFile(owner,origin.folder)
          if(request!==lookup.current)return
          viewAsset(target,{text,offset,page,selector,token:crypto.randomUUID()})
        }catch(error){
          if(request===lookup.current)input.fail(error instanceof Error?error.message:'无法核对引用的项目文件。')
        }
        return
      }
      // Removed text may be quoted from a different delivery in the same project.
      const related=runId&&!runById.has(runId)&&store.list.some(s=>s.projectId===session.projectId&&s.runIds.includes(runId))
        ?store.filesFor(runId).find(f=>f.id===fileId&&f.resource==='delivery-files'):undefined
      const target=floating?.file.id===fileId?floating.file:related??
        input.files.find(f=>f.id===fileId)??filesById.get(fileId)??
        (runId&&runById.has(runId)?store.filesFor(runId,workerId).find(f=>f.id===fileId):resolveFile(fileId))
      if(target)return viewAsset(target,{text,offset,page,selector,token:crypto.randomUUID()})
      return input.fail('找不到原文件。请从原项目或会话重新打开，引用内容仍保留。')
    }
    const source=runById.get(origin.runId)
    if(!source)return input.fail('引用的运行已不可用。')
    if(floating)return floating.fullConversation(source.id)
    if(origin.kind==='git') {
      const branch=git.repo.branches.find(b=>b.name===origin.branch)
      const files=origin.commit?branch?.commits.find(c=>c.hash===origin.commit)?.files:branch?.changes
      const patch=files?.find(f=>f.path===origin.path&&f.runId===origin.runId)
      if(!patch)return input.fail('原变更已不在这个分支或提交中。')
      return desk.openDiff({branch:origin.branch,commit:origin.commit,patch})
    }
    const pages=destinations(source)
    const path=origin.path??pages[0]?.path
    if(!path||!pages.some(p=>p.path===path))return input.fail('原预览页面已不可用。')
    const tab=desk.pages.find(t=>t.kind==='browser'&&t.runId===source.id&&(t.path??pages[0].path)===path)
    if(tab)desk.select(tab.id)
    else desk.route(source.id,path)
    if(origin.selector)requestAnimationFrame(()=>{
      let match:Element|null=null
      try {match=document.querySelector('.preview-desk .browser-page:not([hidden])')?.querySelector(origin.selector!)??null}
      catch { /* A stale selector cannot be used to identify a different element. */ }
      if(!match)return input.fail('找到了原页面，但引用的元素已变化。')
      match.scrollIntoView({block:'center',inline:'nearest'})
      match.setAttribute('data-source-flash','')
      setTimeout(()=>match?.removeAttribute('data-source-flash'),1800)
    })
  }
  function send() {
    if (input.loading||(!draft.text.trim()&&!input.files.length))return
    const cited=draft.citedAttachmentId && filesById.get(draft.citedAttachmentId)
    if(draft.citedAttachmentId && !cited) {
      input.fail('找不到原附件，请取消引用后重新添加。')
      return
    }
    void input.submit(commitMessage,cited||undefined)
  }
  function commitMessage() {
    if(hasPendingConflict('draft.'+session.id))return revealConflict('draft.'+session.id)
    if(floating&&!draft.reference&&!isFolderFileCurrent(floating.file)) {
      input.fail('目录关联已更改，请重新打开文件后发送。')
      return
    }
    const names=input.files.filter(f=>!f.localOnly).map(f=>f.name)
    const body=draft.text.trim() || (names.length?'请查看附件 '+names.join('、'):'本地附件')
    // A preview change does not change the version explicitly cited in the draft.
    const origin=draft.source?runById.get(draft.source):undefined
    const isDelivery=origin&&(origin.status==='review'||draft.referenceOrigin?.kind==='preview'&&
      (origin.status==='feedback'||origin.status==='done'))
    const revision=draft.revise ?? (!parent&&!draft.skipRevision&&!draft.citedAttachmentId&&draft.reference&&isDelivery?origin.id:undefined)
    let added:Turn
    try {
      added = store.addTurn(session.id, {
        body, reference:draft.reference||(floating?floating.file.path??floating.file.name:undefined), referenceText:draft.referenceText, source:parent?.run?.id ?? revision ?? draft.source ?? run?.id,
        referenceOrigin:draft.referenceOrigin??(!draft.reference&&floating?.file.folder?
          {kind:'file',fileId:floating.file.id,folder:floating.file.folder}:undefined),
        parentId:parent?.id, attachments:input.files,citedAttachmentId:draft.citedAttachmentId,
        localFilesOnly:!draft.text.trim() && !names.length,
      },requirements,revision)
    } catch(error) {
      input.fail(error instanceof Error?error.message:'发送失败，已保留草稿')
      return
    }
    if(added.attachments?.length)desk.onSent(added.attachments)
    reader.afterSend()
    input.clear()
    setListing(false)
    // An explicit revision opens its own result tab. A general comment in the
    // floating composer keeps the referenced page in front for further review.
    if (added.runId && (draft.revise || (!desk.expanded && (!run || revision || run.submittedAt&&!file&&!asset)
      && (!collapsed||!!revision||!run&&prefs.showPreview)))) {
      desk.openRun(added.runId)
    }
    setDraft({ text:'', reference:'' })
    setPicking(false)
    if(added.prepared)setRequirements(false)
    if (!added.answer) setSelected(turnId(added.id))
    else setRequirements(false)
    composer.current?.focus()
  }
  function handleKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && (!prefs.ctrlSend || e.ctrlKey || e.metaKey) && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
      e.preventDefault()
      send()
    }
  }
  function open(run: Run) {desk.openRun(run.id)}
  function started(run:Run) {
    setListing(false)
    setRequirements(false)
    open(run)
    requestAnimationFrame(()=>log.current?.scrollTo({top:log.current.scrollHeight}))
  }
  function follow(id:string) {
    const next=runs.find(item=>item.id===id)
    if (!next)return
    setListing(false);setRequirements(false);open(next)
    requestAnimationFrame(()=>{
      const el=log.current?.querySelector<HTMLElement>('[data-message="'+id+'"]')
      el?.scrollIntoView({block:'start'})
    })
  }
  function exchange(item:Run,source?:Turn) {
    return <Exchange key={item.id} run={item} track={track} source={source} store={store} follow={follow}
      followProposal={id=>log.current?.querySelector<HTMLElement>('[data-turn="'+CSS.escape(id)+'"] .pending-task')?.scrollIntoView({block:'center'})}
      onMessageMenu={messageMenu} openFile={viewAsset} show={()=>open(item)} visible={!collapsed && desk.activeTab?.kind==='browser' && run===item}/>
  }
  const revisionTarget=draft.revise?runById.get(draft.revise):undefined
  const header = <div className="session-head">
    <button className="project-link" aria-label={'打开项目 ' + session.project} title={'打开项目 ' + session.project}
      onClick={() => openProject(session.project)}>
      <FolderClosed size={16}/><span className="project-crumb">{session.project}</span>
    </button>
    <ChevronRight className="project-crumb" size={14}/>
    <h1 className="truncate">{session.title}</h1>
    <div className="spacer"/>
    {!listing && !requirements && runs.length>1 && <Menu label="会话中的运行记录" filterLabel="查找运行或编号" className="session-jump" choices={
      runs.map(item=>({
        key:item.id,label:runChoice(item,runs),search:item.id,selected:run === item,
        action:()=>follow(item.id),
      }))
    }><History size={16}/><span>{runs.length} 次运行</span></Menu>}
    <IconButton icon={Search} label="搜索本会话" size={16} aria-keyshortcuts="Control+f" aria-pressed={reader.opened}
      onClick={reader.opened?reader.clear:reader.begin}/>
    <IconButton icon={Files} label="会话文件" size={16} aria-pressed={listing} onClick={()=>{
      setRequirements(false);setListing(!listing)
    }}/>
    <button className="view-records" onClick={() => {setListing(false);setRequirements(!requirements)}}>
      {requirements ? <MessageSquare size={16}/> : <ListChecks size={17}/>}{requirements ? '对话' : '需求'}
    </button>
    {collapsed && (desk.activeTab||run) && <IconButton label="打开交付物" icon={PanelRightOpen}
      onClick={()=>desk.activeTab?desk.select(desk.active):run&&open(run)}/>} 
  </div>
  const footer = <div className="compose-footer">
      {(branch||reader.controls) && <div className="session-meta">
        {branch&&<button className="session-branch" title="查看分支变更"
          onClick={() => openProject(session.project, branch)}>
          <GitBranch size={13}/><span className="truncate">{branch}</span>
        </button>}
        {reader.controls}
      </div>}
      <div className="compose-box">
        <DraftFiles input={input} open={viewAsset} hide={f=>desk.removeFile(f.id)}/>
        {revisionTarget && <div className="ref-line">
          <History size={15}/><span className="truncate">修改「{revisionTarget.title}」的交付</span>
          <IconButton icon={X} size={14} label="取消修改关联" onClick={()=>setDraft({...draft,revise:undefined,skipRevision:true})}/>
        </div>}
        {parent && <div className="ref-line parent-ref">
          <ListPlus size={16}/><span className="truncate" title={parent.title}>添加到「{parent.title}」下</span>
          <IconButton icon={X} size={14} label="取消关联上级需求" onClick={()=>setDraft({...draft,parentId:undefined})}/>
        </div>}
        {draft.reference && <div className="ref-line"><SquareDashedMousePointer size={15}/>
          <ReferenceLink quote={draft} compact locate={locate}/>
          <IconButton label="取消引用" icon={X} size={14} onClick={() => setDraft(clearReference(draft))}/>
        </div>}
        <textarea ref={composer} autoFocus={!floating&&!runs.length&&!turns.length} rows={1} aria-label="会话输入框" readOnly={input.loading}
          value={draft.text} onChange={e => setDraft({ ...draft, text:e.target.value })} onKeyDown={handleKey}
          placeholder={revisionTarget ? '这次交付需要怎么改？' : parent ? '描述这项子需求…' : draft.reference ? '这里需要怎么改？' : requirements ? '提出一项独立的新需求…' : runs.length ? '继续对话，或提出修改要求…' : '描述你想完成的工作…'} />
        <div className="compose-actions">
          {input.pick}
          {asset&&<button className="pick web-element-action" title="选取网页元素" aria-label="选取网页元素" onClick={()=>{
            desk.showChat(false)
            window.dispatchEvent(new Event('workbench-select-element'))
          }}><SquareDashedMousePointer size={16}/></button>}
          {asset ? <button className="pick" disabled={asset.localOnly||!isFolderFileCurrent(asset)} onClick={()=>quoteFile(asset)}>
            <FileText size={16}/>引用文件
          </button> : file ? <button className="pick" onClick={() => attachFile(file)}>
            <FileText size={16}/>引用文件
          </button> : !collapsed && run && desk.activeTab?.kind==='browser' && <button className="pick" aria-pressed={picking} onClick={() => {if(desk.expanded)desk.showChat(false);setPicking(!picking)}}>
            <SquareDashedMousePointer size={17}/>{picking ? '取消选取' : '引用预览'}
          </button>}
          <div className="spacer"/>
          {input.files.length>0 && <small>{input.files.length} / 10</small>}
          <IconButton icon={ArrowUp} label="发送需求" size={18} disabled={input.loading||(!draft.text.trim()&&!input.files.length)} onClick={send} className="send"/>
        </div>
      </div>
    </div>
  function messageMenu(e:React.MouseEvent,text:string) {
    const selection=window.getSelection()
    const root=e.currentTarget as HTMLElement
    const entry=root.dataset.entryKey?root:root.querySelector<HTMLElement>('p[data-entry-key]')
    const range=selection?.rangeCount?selection.getRangeAt(0):undefined
    const selected=range&&entry?.contains(range.commonAncestorContainer)?range.toString():''
    let offset=0
    if(selected&&range&&entry) {
      const before=range.cloneRange()
      before.selectNodeContents(entry)
      before.setEnd(range.startContainer,range.startOffset)
      offset=before.toString().length
    }
    const key=entry?.dataset.entryKey
    menuFor(e,[
      {label:selected?'复制所选文字':'复制消息',icon:Copy,action:()=>void copyText(selected||text)},
      {label:'引用消息',icon:MessageSquare,action:()=>{
        setDraft(old=>({...old,reference:'会话 / '+(selected||text).slice(0,90),referenceText:selected||text,
          referenceOrigin:key?{kind:'message',key,offset}:undefined,source:undefined,citedAttachmentId:undefined}))
        focusInput()
      }},
      {label:'放入输入框',icon:ArrowUp,action:()=>{
        setDraft(old=>({...old,text:[old.text,selected||text].filter(Boolean).join('\n')}))
        focusInput()
      }},
    ])
  }
  const groups=useMemo(()=>groupRuns(turns,runs),[turns,runs])
  // Typing and search state should not rebuild every completed exchange.
  const transcript=useMemo(()=>floating?null:<>
          {runs.filter(item=>!item.submittedAt).map(item=>exchange(item))}
          {turns.map(turn => {
            const history=groups.get(turn.id)??[]
            return <div key={turn.id} className="turn" data-turn={turn.id}>
            <div className="user-says" onContextMenu={e=>messageMenu(e,turn.body)}>
              {turn.reference && <small data-entry-key={'reference/'+turn.id} title={turn.referenceText}><SquareDashedMousePointer size={14}/><ReferenceLink quote={turn} locate={locate}/></small>}
              <p data-entry-key={'turn/'+turn.id}>{turn.body}</p>
              {turn.attachments?.length ? <FileList files={turn.attachments} open={viewAsset}/> : null}
            </div>
            {turn.answer ? <p className="sample-answer" data-entry-key={'answer/'+turn.id} onContextMenu={e=>messageMenu(e,turn.answer!)}>{turn.answer}</p> :
              <button className="recorded" onClick={()=>{setSelected(turnId(turn.id)); setRequirements(true)}}>
                <ListChecks size={15}/>{turn.parentId ? '已记入子需求' : '已记入主需求'}<ChevronRight size={12}/>
              </button>}
            {turn.prepared && turn.proposal?.status==='proposed' && <PendingTask turn={turn} store={store} started={started}/>}
            {history.map((record,index)=><div key={record.id} data-message={record.id} className="turn-run">
              {index>0&&<small>第 {index+1} 次执行</small>}
              {exchange(record,turn)}
            </div>)}
          </div>})}

  </>,[turns,groups,runs,store,collapsed,desk.active,desk.pages,desk.expanded,git.repo,input.files,track,!!floating])
  const content = <div className="session-column" {...input.handlers}>
    {input.hint}
    {listing ? <SessionFiles session={session} store={store} open={viewAsset} active={asset?.id} memory={memory} track={track}
        follow={f=>f.messageId?jump({key:'file/'+f.id}):f.runId&&follow(f.runId)}/> :
      requirements ? <RequirementTree forest={forest} scopeKey={'session.'+session.id} selected={selected} select={setSelected}
          inline={node => <RequirementDetail key={node.id} node={node} track={track} close={()=>setSelected(undefined)}
            returnToProposal={()=>{focusTurn.current=node.turn?.id; setRequirements(false)}}
            jump={setSelected} addChild={()=>addUnder(node)}
            openFile={ref=>{
              const source = runs.find(item=>item.id===ref.patch.runId)
              if (source) desk.openDiff(ref)
            }}/>}/>
      : <>{reader.findBar}<div className="thread-stage"><div className="thread" data-long={runs.length>32} role="log" aria-label="会话消息" ref={log}>
          {!runs.length && !turns.length && <div className="new-thread"><Glyph glyph="orchestrator"/>
            <h2>想在「{session.project}」里做什么？</h2>
            <p><span>直接说需求，也可以拖入参考文件。</span><span>Agent 会选择合适的工作流。</span></p>
          </div>}
          {transcript}
        </div></div></>}
    {!desk.expanded&&footer}
  </div>
  const dock=<AgentDock desk={desk} latest={turns.at(-1)} runs={runs} input={input} sessionName={floating?.destination??session.title}
    openConversation={floating?()=>floating.fullConversation():()=>{setRequirements(false);setListing(false);desk.maximize(false)}}
    hasDraft={!!draft.text||!!draft.reference||input.files.length>0}>{footer}</AgentDock>
  if(floating)return dock
  return <Workspace split="preview" companionHidden={collapsed} header={header} panels={[{id:'chat',content}]}
    companion={desk.pages.length>0&&<PreviewDesk desk={desk} runs={runs} store={store} turns={turns}
      track={track} started={started} revise={revise} quote={quote} quoteFile={quoteFile} dock={dock}/>}/>
}

