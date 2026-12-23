import {Fragment,useEffect,useLayoutEffect,useRef,useState} from 'react'
import {ChevronDown,ChevronRight,Copy,FileText,GitBranch,GitCommitHorizontal,MessageSquare,Network,Search,X} from 'lucide-react'
import {IconButton,Menu} from '../../shared/ui'
import {copyText,menuFor} from '../../shared/context'
import {get,segment,errorText} from '../api'
import {workspaceURL,type WorkerSpace} from '../development/workspace'
import {useRecordSync} from './useRecordSync'
import type {RecordProps} from './ProjectRecords'
import './gitHistory.css'

type Commit={id:string;parents:string[];title:string;author:string;createdAt:number;refs:string[];runIds:string[]}
type LogPage={available:boolean;defaultRef:string|null;refs:{name:string;commit:string}[];commits:Commit[];hasMore:boolean}
type Changes={commit:Commit;changes:{status:string;path:string}[];total:number;hasMore:boolean}
type Filter={ref?:string;allBranches?:boolean;runId?:string}
const hash=(id:unknown)=>typeof id==='string'&&/^[0-9a-f]{40}([0-9a-f]{24})?$/.test(id)
const strings=(items:unknown)=>Array.isArray(items)&&items.every(item=>typeof item==='string')
const status:Record<string,string>={A:'新增',M:'修改',D:'删除',T:'类型变更',U:'未合并'}
const timestamp=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})

function validate(value:unknown) {
  const page=value as LogPage
  if(!page||typeof page.available!=='boolean'||typeof page.hasMore!=='boolean'||
      !(page.defaultRef===null||typeof page.defaultRef==='string')||
      !Array.isArray(page.refs)||!page.refs.every(row=>row&&typeof row.name==='string'&&hash(row.commit))||
      !Array.isArray(page.commits)||!page.commits.every(row=>row&&hash(row.id)&&strings(row.parents)&&row.parents.every(hash)&&
        strings(row.refs)&&strings(row.runIds)&&typeof row.title==='string'&&typeof row.author==='string'&&
        Number.isFinite(row.createdAt)&&Number.isFinite(new Date(row.createdAt*1000).getTime()))||
      page.hasMore&&!page.commits.length)throw Error('提交记录不完整，请重试。')
  return page
}

function merge(previous:LogPage|undefined,row:LogPage,offset:number):LogPage {
  if(!previous||!row.available)return row
  if(offset) {
    const commits=new Map([...previous.commits,...row.commits].map(c=>[c.id,c]))
    return {...row,commits:[...commits.values()]}
  }
  if(!row.hasMore||previous.defaultRef!==row.defaultRef)return row
  // Keep later pages only if the new history intersects the loaded ancestry.
  // Never attribute an abandoned branch's commits to an unrelated new head.
  const boundary=previous.commits.findIndex(c=>c.id===row.commits.at(-1)?.id)
  if(boundary<0||boundary===previous.commits.length-1)return row
  const tail=previous.commits.slice(boundary+1)
  const commits=new Map([...row.commits,...tail].map(c=>[c.id,c]))
  return {...row,commits:[...commits.values()],hasMore:previous.hasMore}
}

function Patch({url,id,file,active}:{url:string;id:string;file:string;active:boolean}) {
  const [result,store]=useState<{text?:string;error?:string}>()
  useEffect(()=>{
    if(!active||result)return
    const controller=new AbortController()
    const {signal}=controller
    void get(url+'&file='+encodeURIComponent(file),signal).then(data=>{
      if(signal.aborted)return
      if(data?.commit!==id||data?.path!==file||typeof data?.patch!=='string')throw Error('文件差异不属于这次提交。')
      store({text:data.patch})
    }).catch(e=>{if(!signal.aborted)store({error:errorText(e)})})
    return ()=>controller.abort()
  },[url,id,file,result,active])
  if(result?.error)return <p className="hg-notice" role="alert">{result.error}</p>
  if(!result?.text)return <p className="hg-notice" role="status">正在读取差异…</p>
  return <PatchText file={file} text={result.text}/>
}

export function PatchText({file,text}:{file:string;text:string}) {
  return <pre tabIndex={0} aria-label={file+' 的变更'} className="hg-patch">{text.trimEnd().split('\n').map((line,i)=>
    <span key={i} data-marker={line.startsWith('@@')?'hunk':line[0]}>{line+'\n'}</span>)}</pre>
}

function CommitChanges({path,id,active,runId,patch}:{path:string;id:string;active:boolean;runId?:string;patch:boolean}) {
  const [data,store]=useState<Changes>()
  const [open,select]=useState('')
  const url=path+'?commit='+id+(patch&&runId?'&runId='+segment(runId):'')
  const [error,warn]=useState('')
  const [attempt,retry]=useState(0)
  useEffect(()=>{
    if(!active||data)return
    const controller=new AbortController()
    const {signal}=controller
    warn('')
    void get<Changes>(url,signal).then(result=>{
      if(signal.aborted)return
      if(result?.commit?.id!==id||!Array.isArray(result.changes)||!Number.isSafeInteger(result.total)||
        result.total<result.changes.length||typeof result.hasMore!=='boolean'||
        !result.changes.every(f=>typeof f?.status==='string'&&typeof f.path==='string'))
        throw Error('变更记录与所选提交不符。')
      store(result)
    }).catch(e=>{if(!signal.aborted)warn(errorText(e))})
    return ()=>controller.abort()
  },[active,data,id,url,attempt])
  if(error)return <div role="alert" className="hg-notice">{error}<button onClick={()=>retry(n=>n+1)}>重试详情</button></div>
  if(!data)return <p role="status" className="hg-notice">正在读取变更文件…</p>
  return <div className="hg-changes">
    <div>变更文件 {data.total}{data.hasMore&&<span>　仅显示前 {data.changes.length} 项</span>}</div>
    {data.changes.map(item=><Fragment key={item.path}>
      <button title={(patch?'查看差异 ':'复制路径 ')+item.path} aria-expanded={patch?open===item.path:undefined}
      onClick={()=>patch?select(open===item.path?'':item.path):void copyText(item.path)}
      onContextMenu={e=>menuFor(e,[{label:'复制文件路径',icon:Copy,action:()=>copyText(item.path)}])}>
      <FileText size={14}/><span>{item.path}</span><small>{Object.hasOwn(status,item.status)?status[item.status]:item.status}</small>
      {patch&&(open===item.path?<ChevronDown size={14}/>:<ChevronRight size={14}/>)}
    </button>
    {open===item.path&&<Patch url={url} file={item.path} id={id} active={active}/>}
    </Fragment>)}
  </div>
}

export function GitHistory({project,active,openRun,openSession,space}:RecordProps&{space?:WorkerSpace}) {
  const path=space?workspaceURL(project.id,space)+'git-history':'/projects/'+segment(project.id)+'/git-history'
  const [scope,filter]=useState<Filter>({})
  const [page,store]=useState<LogPage>()
  const [offset,more]=useState(0)
  const [selected,select]=useState('')
  const [query,search]=useState('')
  const list=useRef<HTMLDivElement>(null)
  const params=new URLSearchParams({limit:'40',offset:String(offset)})
  if(scope.ref)params.set('ref',scope.ref)
  if(scope.runId)params.set('runId',scope.runId)
  if(scope.allBranches)params.set('allBranches','1')
  // A paged request temporarily takes over the single polling slot.
  const {value,error,loading,retry}=useRecordSync({path:path+'?'+params,active,parse:validate})
  const bookmark=useRef<{id:string;y:number}|undefined>(undefined)
  useLayoutEffect(()=>{
    if(!value)return
    const root=list.current
    if(root&&root.scrollTop>0){
      const y=root.getBoundingClientRect().top
      const anchor=[...root.querySelectorAll<HTMLElement>('article')].find(el=>el.getBoundingClientRect().bottom>y)
      if(anchor?.dataset.sha)bookmark.current={id:anchor.dataset.sha,y:anchor.getBoundingClientRect().top-y}
    }
    store(prev=>merge(prev,value,offset))
    if(offset)more(0)
  },[value,offset])
  useLayoutEffect(()=>{
    const root=list.current
    const saved=bookmark.current
    bookmark.current=undefined
    if(!root||!saved)return
    const el=root.querySelector<HTMLElement>('[data-sha="'+saved.id+'"]')
    if(el)root.scrollTop+=el.getBoundingClientRect().top-root.getBoundingClientRect().top-saved.y
  },[page])
  function change(next:Filter){
    if(scope.allBranches===next.allBranches&&scope.ref===next.ref&&scope.runId===next.runId)return
    list.current?.scrollTo({top:0})
    select('');filter(next);more(0);store(undefined)
  }
  const source=project.runs.find(run=>run.id===scope.runId)
  const branch=scope.allBranches?'所有分支':scope.ref??(scope.runId?'该次运行':page?.defaultRef||'当前分支')
  const terms=query.trim().toLowerCase().split(/\s+/)
  const commits=page?.commits.filter(c=>{
    const text=[c.title,c.author,c.id,...c.refs,...c.runIds].join(' ').toLowerCase()
    return terms.every(term=>text.includes(term))
  })??[]
  return <section className="host-git" aria-label="Git 历史">
    <header>
      {space?<span className="dev-line dev-bound-ref"><GitBranch size={15}/><span className="truncate">{branch}</span></span>:
      <Menu className="hg-btn" label="选择 Git 分支" align="left" filterLabel="查找本地分支" choices={[
        {label:scope.runId?'此运行的全部记录':'当前分支',selected:!scope.allBranches&&!scope.ref,action:()=>change({runId:scope.runId})},
        {label:'所有分支',selected:!!scope.allBranches,action:()=>change({allBranches:true})},
        ...page?.refs.map(ref=>({key:'ref-'+ref.name,label:ref.name,selected:ref.name===scope.ref,
          action:()=>change({ref:ref.name,runId:scope.runId})}))??[],
      ]}><GitBranch size={15}/><span className="truncate">{branch}</span><ChevronDown size={13}/></Menu>}
      {!space&&!!project.runs.length&&<Menu className="hg-btn" label="按运行查看提交" filterLabel="查找运行" choices={[
        {label:'整个项目',selected:!scope.runId,action:()=>change({})},
        ...project.runs.map(run=>({key:run.id,label:run.title+' · '+run.id,selected:scope.runId===run.id,action:()=>change({runId:run.id})})),
      ]}><Network size={15}/><span className="truncate">{source?.title||scope.runId||'整个项目'}</span><ChevronDown size={13}/></Menu>}
    </header>
    <div className="hg-search" role="search"><Search size={15}/><input type="search" value={query}
      placeholder="查找已加载的提交、作者或哈希" aria-label="搜索已加载的提交" onChange={e=>search(e.target.value)}/>
      {query&&<IconButton label="清除提交搜索" icon={X} size={14} onClick={()=>search('')}/>}
    </div>
    <div data-scroll ref={list}>
      {page&&!commits.length&&<p className="hg-notice">{!page.available?'当前项目没有可读取的 Git 仓库。':
        query?'已加载的记录中没有匹配项。':scope.runId?'本次运行暂无关联提交。':'当前范围内暂无提交。'}</p>}
      {commits.map(commit=>{
        const expanded=selected===commit.id
        const toggle=()=>select(expanded?'':commit.id)
        const title=commit.title||'无标题提交'
        const stamp=new Date(commit.createdAt*1000)
        // Only the server's explicit links identify runs. The source session
        // can differ from the conversation holding the archived run.
        const linked=commit.runIds.flatMap(id=>project.runs.find(run=>run.id===id)??[])
        return <article key={commit.id} data-sha={commit.id} data-expanded-row={expanded} onContextMenu={e=>menuFor(e,[
          {label:expanded?'收起变更文件':'查看变更文件',icon:FileText,action:toggle},
          {label:'复制提交哈希',icon:Copy,action:()=>copyText(commit.id)},
          {label:'复制提交标题',icon:Copy,action:()=>copyText(title)},
          ...linked.map(run=>({label:'查看运行 '+run.title,icon:Network,action:()=>openRun(run.id,'graph')})),
        ])}>
          <button className="hg-entry" aria-expanded={expanded} onClick={toggle}>
            <GitCommitHorizontal size={16}/>
            <span><b className={expanded?'':'truncate'}>{title}</b><small><span className="truncate">{commit.author}</span>
              <time dateTime={stamp.toISOString()}>{timestamp.format(stamp)}</time><span title={commit.id}>{commit.id.slice(0,8)}</span></small>
              {!!commit.refs.length&&<small className="truncate">{commit.refs.join('　')}</small>}
            </span>
            <ChevronRight size={14}/>
          </button>
          {expanded&&<div className="hg-detail">
            <button className="hg-copy" aria-label="复制提交哈希" title={commit.id} onClick={()=>void copyText(commit.id)}>
              <span className="truncate">{commit.id}</span><Copy size={13}/>
            </button>
            {linked.map(run=>{
              const sid=run.sourceSessionId??run.sessionId
              const target=project.sessions.find(s=>s.id===sid&&!s.archived)
              return <div className="hg-origin" key={run.id}>
                <button className="hg-btn" title={run.id} onClick={()=>openRun(run.id,'graph')}>
                  <Network size={14}/><span className="truncate">{run.title}</span>
                </button>
                {target&&<button className="hg-btn" onClick={()=>openSession(target.id,run.sourceSessionId?run.sourceMessageId:undefined)}>
                  <MessageSquare size={14}/>来源会话</button>}
              </div>
            })}
            {commit.runIds.filter(id=>!linked.some(r=>r.id===id)).map(id=><p key={id}>关联运行　{id}</p>)}
            <CommitChanges path={path} id={commit.id} active={active} runId={scope.runId} patch={project.capabilities?.gitPatch===true}/>
          </div>}
        </article>
      })}
      {loading&&(!page||!!offset)&&<p className="hg-notice" role="status">正在读取提交记录…</p>}
      {error&&<div role="alert" className="hg-notice">{error}<button onClick={retry}>重试读取</button></div>}
      {page?.hasMore&&!offset&&!error&&(page.commits.length<=100000?
        <button className="hg-btn hg-more" onClick={()=>more(page.commits.length)}>加载更早的提交<ChevronDown size={14}/></button>:
        <p className="hg-notice">已到历史记录读取上限，请按分支或运行查看。</p>)}
    </div>
  </section>
}
