import { useEffect, useRef, useState } from 'react'
import { ArrowUp, ArrowUpRight, Check, CheckCheck, ChevronDown, CircleCheck, CircleDashed, CircleX, FileText, Headphones, Image, Mic, MicOff, Monitor, Pause, Play, RotateCcw,
  Phone, PhoneOff, UserRound, Volume2, Plus } from 'lucide-react'
import { Browser, type Destination } from './Browser'
import { type Run, instanceState } from '../data/runs'
import { sampleOf } from '../data/sessionSamples'
import { Glyph } from '../shared/Glyph'
import { StatusMark } from '../topology/Graph'
import { clock, labels } from '../dispatch/model'
import { canRetry, observing } from './runtime'
import type { ConversationStore } from './model'
import { IconButton } from '../shared/ui'
import { Landscape } from './Landscape'
import './artifact.css'

function Portrait() {
  return <svg width="36" height="36" viewBox="0 0 40 40" aria-hidden="true">
    <circle cx="20" cy="20" r="20" fill="var(--mid)"/>
    <path d="M4 32q4-6 12-7h9q8 1 11 7c-6 11-25 11-32 0" fill="#303030"/>
    <path d="M16 24v4q4 5 9 0v-5l3-12-15 1Z" fill="#eaeaea"/>
    <path d="M12 11q-2 17 8 16 10-1 8-17Z" fill="#f6f6f6"/>
    <path d="M10 21Q6 12 12 9q4-7 13-3 8 4 4 15l-3-5-2-5q-3 4-10 5l-2 5Z" fill="#222"/>
    <path d="M16 19v1m7-1v1m-5 3q2 1 4-.2" stroke="#222" fill="none" strokeLinecap="round"/>
  </svg>
}

function VoiceBar({ seconds, end }: { seconds: number; end: () => void }) {
  const [muted, setMuted] = useState(false)
  const [speaker, setSpeaker] = useState(false)
  return <div className="voice-bar" data-ref="通话状态栏">
    <span className={'wave' + (muted ? ' muted' : '')} data-ref="声音波形">
      {[7,13,20,11,23,12,6,17,11,20,8,6,12,9,5].map((h,i) =>
        <i key={i} style={{ height:h, animationDelay: (-i*.37)+'s' }}/>)}
    </span>
    <span className="call-duration">{muted ? '已静音' : '通话中'} <time>{clock(seconds).slice(seconds < 3600 ? 3 : 0)}</time></span>
    <span className="spacer" />
    <IconButton data-ref="静音按钮" icon={muted ? MicOff : Mic} label={muted ? '取消静音' : '静音'}
      aria-pressed={muted} onClick={() => setMuted(!muted)} />
    <IconButton data-ref="音频输出按钮" icon={speaker ? Headphones : Volume2}
      label={speaker ? '切换到扬声器' : '切换到耳机'} aria-pressed={speaker} onClick={() => setSpeaker(!speaker)}/>
    <IconButton data-ref="挂断按钮" icon={PhoneOff} label="挂断" className="hangup" onClick={end}/>
  </div>
}

function Messenger({ voice, open }: { voice:boolean; open:(path:string)=>void }) {
  const [seconds, setSeconds] = useState(78)
  const [inCall, setCall] = useState(voice)
  const [read, setRead] = useState(voice)
  const [messages, setMessages] = useState<{ text:string; call?:boolean }[]>([])
  const [text, setText] = useState('')
  const feed = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!inCall) return
    const timer = setInterval(() => setSeconds(n => n + 1), 1000)
    return () => clearInterval(timer)
  }, [inCall])
  useEffect(() => {
    if (messages.length) feed.current?.scrollTo({ top:feed.current.scrollHeight })
  }, [messages])
  function endCall() {
    setCall(false)
    setMessages([...messages, {call:true, text:'通话时长 ' + clock(seconds).slice(seconds < 3600 ? 3 : 0)}])
  }
  return <div className="messenger">
    <div className="contact" data-ref="联系人信息">
      <button className="open-contact" data-preview-href="/contact" data-ref="联系人资料" onClick={() => open('/contact')} title="查看联系人资料">
        <Portrait/><b>林远</b><ArrowUpRight size={13}/>
      </button>
      {!read && <span className="unread-total">2 条未读</span>}
      <div className="spacer"/>
      {!voice && <button data-ref="标为已读按钮" className="mark-read" disabled={read} onClick={() => setRead(true)}>
        <CheckCheck size={16}/>{read ? '已读' : '标为已读'}
      </button>}
      {voice && !inCall && <IconButton label="发起语音通话" icon={Phone} data-ref="发起通话按钮"
        onClick={() => { setCall(true); setSeconds(0) }}/>}
    </div>
    {inCall && <VoiceBar seconds={seconds} end={endCall}/>}
    <div ref={feed} className="example-messages" data-scroll>
      <time>今天 14:26</time>
      <div className="reply" data-ref="收到的消息">周六要不要一起去山里？</div>
      <button className="picture" data-preview-href="/photos/mountains" data-ref="聊天图片" title="查看原图" onClick={() => open('/photos/mountains')}><Landscape/></button>
      <div className="reply mine" data-ref="发出的消息">好啊，还是上次看日出的地方吗？</div>
      <div className="reply" data-ref="收到的消息">这次换条路线，从北坡上去。</div>
      <div className="reply" data-ref="收到的消息">我打给你，咱们对一下时间。</div>
      {messages.map(({text,call},i) => <div key={i} className="reply mine" data-ref={call ? '通话记录' : '发出的消息'}>
        {call && <Phone size={14}/>}{text}
      </div>)}
    </div>
    <form data-ref="聊天输入栏" className="example-input" onSubmit={e => {
      e.preventDefault()
      if (!text.trim()) return
      setMessages([...messages,{text:text.trim()}])
      setText('')
    }}>
      <input placeholder="输入消息" aria-label="交付物中的消息输入框" value={text} onChange={e => setText(e.target.value)}/>
      <IconButton label="发送预览消息" icon={ArrowUp} disabled={!text.trim()} type="submit"/>
    </form>
  </div>
}

function ChatPages({ path, open, voice }:{path:string;open:(path:string)=>void;voice:boolean}) {
  // Keep the chat mounted to preserve the in-progress call, unsubmitted text and messages.
  return <>
    <div className="browser-page" hidden={path !== '/chat'}><Messenger voice={voice} open={open}/></div>
    {path === '/contact' && <div className="browser-page">
      <section className="preview-contact" data-ref="联系人资料" data-scroll>
        <Portrait/><h2>林远</h2>
        <button data-preview-href="/chat" onClick={() => open('/chat')}>返回聊天</button>
        <button className="picture" data-preview-href="/photos/mountains" data-ref="共享图片" onClick={() => open('/photos/mountains')}>
          <span>共享图片</span><Landscape/>
        </button>
      </section>
    </div>}
    {path === '/photos/mountains' && <div className="browser-page">
      <figure className="preview-photo" data-ref="远山和松林版画" data-scroll>
        <Landscape/>
        <figcaption>远山和松林
          <button data-preview-href="/chat" onClick={() => open('/chat')}>返回聊天</button>
        </figcaption>
      </figure>
    </div>}
  </>
}

function Evidence({run}:{run:Run}) {
  if(!run.checks?.length)return null
  const verdict=run.status==='failed'?'未通过':run.deliveredAt?'通过':run.status==='stopped'?'已中断':'进行中'
  return <details className="evidence" open={run.status==='failed'}>
    <summary><FileText size={15}/>机器检查{verdict}　{run.checks.filter(c=>c.status==='pass').length} / {run.checks.length}<ChevronDown size={14}/></summary>
    {run.checks.map(c=>{
      const Icon=c.status==='pass'?CircleCheck:c.status==='fail'?CircleX:CircleDashed
      return <div className="check-line" key={c.label}><Icon size={15}/><p><span>{c.label}</span>{c.detail}</p></div>
    })}
    <small>预演仅核对派工和交付记录，未运行项目测试。</small>
  </details>
}

export function destinations(run:Run):Destination[] {
  const active = observing(run)
  const sample = sampleOf(run)
  const chat = run.id === 'voice' || run.id === 'unread'
  return active ? [{path:'/document',title:run.phase&&run.status==='running'?'机器检查中':labels[run.status],icon:FileText}] : chat ? [
    {path:'/chat',title:sample.artifactTitle,icon:Monitor},
    {path:'/contact',title:'林远的资料',icon:UserRound},
    {path:'/photos/mountains',title:'远山和松林',icon:Image},
  ] : [
    {path:'/document',title:sample.artifactTitle,icon:FileText},
    ...sample.paragraphs.map((p,i) => ({path:'/section/'+(i+1),title:p.title,icon:FileText})),
  ]
}

type ArtifactProps={
  store:ConversationStore;started:(run:Run)=>void
  run: Run; picking:boolean; toggle:() => void; quote:(name:string,detail?:string) => void; close:() => void; accept:() => void; accepted:boolean; revise:()=>void
  active:boolean;expanded:boolean;onExpandedChange:(value:boolean)=>void;initialPath?:string
  openPage:(path:string)=>void;onPageChange:(page:Destination)=>void;add?:()=>void
}
export function Artifact({ run, picking, toggle, quote, close, accept, accepted, revise,store,started,add,...browser }:ArtifactProps) {
  const active=observing(run)
  const sample=sampleOf(run)
  const chat=run.id==='voice'||run.id==='unread'
  const pages=destinations(run)
  const controls = accepted ? <>
    <button className="revise-delivery" onClick={revise}>提出修改</button>
    <span className="mark-read"><Check size={14}/>已验收</span></> :
    run.status==='feedback' ? <span className="mark-read">已反馈</span> :
    run.status === 'review' ? <>
      <button className="revise-delivery" onClick={revise}>提出修改</button>
      <button onClick={accept} className="accept"><Check size={14}/>验收通过</button>
    </> : null
  const tools=()=> <>{controls}{add&&<IconButton label="新建预览标签页" size={16} icon={Plus} onClick={add}/>}</>
  return <Browser {...browser} host={run.submittedAt ? run.id.slice(0,12) : run.id} pages={pages} tools={tools} close={close} quote={quote} picking={picking} toggle={toggle}>
    {(path,open) => {
      if (active) return <div className="browser-page" key="progress">
        <article className="reading run-progress" data-scroll>
          <div className="progress-caption">
            <StatusMark state={instanceState(run,run.workers[0])}/>{run.workflow}　{run.workflowVersion && 'v'+run.workflowVersion}
            <time>{clock(run.elapsed)}</time>
          </div>
          <h2 data-ref={run.title}>{run.title}</h2>
          <p>{run.status==='failed'?'机器检查未通过，原版本保持不变。':run.status==='stopped'?'本次执行已停止，历史记录已保留。':
            run.status==='queued'?'队列第 '+run.position+' 位，上一轮结束后自动开始。':
            run.status==='paused'?'执行已暂停，进度已保存。':'完成机器检查后，这里将显示交付说明。'}</p>
          <div className="execution-links">
            {run.status==='running'&&<button className="plan-action" onClick={()=>store.control(run,'pause')}><Pause size={14}/>暂停执行</button>}
            {run.status==='paused'&&<button className="plan-action" onClick={()=>store.control(run,'resume')}><Play size={14}/>恢复执行</button>}
            {run.status==='queued'&&<button className="plan-action" onClick={()=>store.control(run,'stop')}>撤回排队</button>}
            {canRetry(run)&&<button className="plan-action start-plan" onClick={()=>{const next=store.retry(run);if(next)started(next)}}>
              <RotateCcw size={14}/>重试原需求</button>}
            {run.retriedBy&&<button className="plan-action" onClick={()=>{const next=store.records.find(r=>r.id===run.retriedBy);if(next)started(next)}}>查看重试记录</button>}
          </div>
          {(run.phase||run.status==='failed')&&<Evidence run={run}/>}
          <ol>
            {run.workers.map(worker=><li key={worker.id} data-ref={worker.name+' / '+worker.task}>
              <Glyph glyph={worker.glyph}/>
              <div><b>{worker.name}</b>
                <span className="truncate">{worker.action}</span></div>
              <StatusMark state={instanceState(run,worker)}/>
            </li>)}
          </ol>
        </article>
      </div>
      if (chat) return <ChatPages path={path} open={open} voice={run.id === 'voice'}/>
      const section = sample.paragraphs[pages.findIndex(page => page.path === path) - 1]
      return <>
        <div className="browser-page" hidden={!!section}>
          <article className="reading" data-scroll>
            <h2 data-ref={sample.artifactTitle}>{sample.artifactTitle}</h2>
            <Evidence run={run}/>
            {sample.paragraphs.map((p,i) => <section key={pages[i+1].path} data-ref={p.title}>
              <h3><button data-preview-href={pages[i+1].path} onClick={() => open(pages[i+1].path)} title="单独阅读本节">
                {p.title}<ArrowUpRight size={14}/>
              </button></h3>
              <p>{p.text}</p>
            </section>)}
          </article>
        </div>
        {section && <div className="browser-page">
          <article className="reading" data-scroll key={path}>
            <button className="return-to-document" data-preview-href="/document" onClick={() => open('/document')}>返回全文</button>
            <section data-ref={section.title}>
              <h2>{section.title}</h2>
              <p>{section.text}</p>
            </section>
          </article>
        </div>}
      </>
    }}
  </Browser>
}


