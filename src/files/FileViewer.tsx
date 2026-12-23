import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react'
import { BookOpen, Check, CodeXml, Copy, Download, Expand, FileQuestion, Globe, Image as ImageIcon, Minimize2, Minus, Plus, Quote, SquareDashedMousePointer, WrapText, X } from 'lucide-react'
import { IconButton } from '../shared/ui'
import { downloadFile, fileBlob, fileKind, fileSize, type FileItem, type FileKind } from './files'
import { menuFor, copyText, type ContextAction } from '../shared/context'
import {ElementPicker} from './ElementPicker'
import { StaticPage } from './StaticPage'
import { FileIcon } from './FileList'
import { markRange, selectionIn, sourceBounds, sourceRange, type FileQuote, type FileReveal } from './fileAnchors'
import { isFolderFileCurrent, previousFolderPath, subscribeFolderFiles } from './folderAnchors'
import './files.css'

export type {FileAnchor,FileReveal} from './fileAnchors'

const PdfView=lazy(async()=>({default:(await import('./PdfView')).PdfView}))

type Props = {
  initialWeb?:boolean
  file:FileItem; close:()=>void; blob?:File; sourceLabel?:string
  onQuote?:FileQuote
  edit?:()=>void
  reveal?:FileReveal
  expanded?:boolean
  onExpandedChange?:(value:boolean)=>void
  active?:boolean
}
type Content =
  | {type:'text';text:string;truncated:boolean}
  | {type:'media';src:string;kind:FileKind}
  | {type:'pdf';data:Blob}
  | {type:'message';message:string;missing?:boolean}

const origins = {user:'我的附件',agent:'Agent 简报',worker:'Worker 产物'}
const fallback:Content = {type:'message',message:'暂不支持在线预览此格式，可下载后查看。'}
const textLimit = 1024*1024

async function readText(data:Blob):Promise<Content> {
  const bytes = new Uint8Array(await data.slice(0,textLimit).arrayBuffer())
  const big = bytes[0] === 0xfe && bytes[1] === 0xff
  const little = bytes[0] === 0xff && bytes[1] === 0xfe
  if (!big && !little && bytes.includes(0)) return fallback
  const decoder = new TextDecoder(little ? 'utf-16le' : big ? 'utf-16be' : 'utf-8')
  const truncated = data.size > bytes.length
  const text = decoder.decode(bytes,{stream:truncated})
  return {type:'text',text,truncated}
}

async function preview(file:FileItem,data:Blob):Promise<Content> {
  if (!data.size) return {type:'message',message:'这是一个空文件。'}
  const kind = fileKind(file)
  if (kind === 'file') return fallback
  if (kind === 'text') return readText(data)
  if (kind === 'pdf') {
     const header = await data.slice(0,8).text()
    const tail = await data.slice(-1024).text()
    if (!/^%PDF-\d\.\d/.test(header) || !tail.includes('%%EOF')) {
      return {type:'message',message:'无法识别 PDF 内容，请检查文件是否完整。'}
    }
    return {type:'pdf',data}
  }
  return {type:'media',kind,src:URL.createObjectURL(data)}
}

function ImageView({source,name,fail,actions,error,quote}:{
  source:string;name:string;fail:()=>void;actions:ContextAction[]
  error:(text:string)=>void;quote?:()=>void
}) {
  const [ratio,scale] = useState<number>()
  const [width,setWidth] = useState(0)
  const area = useRef<HTMLDivElement>(null)
  const image = useRef<HTMLImageElement>(null)
  function zoom(multiplier:number) {
    if (image.current && width) {
      const actual = ratio ?? image.current.clientWidth / width
      scale(Math.min(5,Math.max(.02,actual*multiplier)))
    }
  }
  useLayoutEffect(()=>{
    const box=area.current!
    box.scrollLeft = (box.scrollWidth-box.clientWidth)/2
    box.scrollTop = (box.scrollHeight-box.clientHeight)/2
  },[ratio])
  async function copyImage() {
    try {
      const img=image.current!
      const canvas=document.createElement('canvas')
      canvas.width=img.naturalWidth
      canvas.height=img.naturalHeight
      const ctx=canvas.getContext('2d')
      if(!ctx) throw Error()
      ctx.drawImage(img,0,0)
      const png=new Promise<Blob>((resolve,reject)=>canvas.toBlob(value=>value?resolve(value):reject(),'image/png'))
      await navigator.clipboard.write([new ClipboardItem({'image/png':png})])
      error('图片已复制')
    } catch { error('无法复制图片，请检查剪贴板权限或下载原文件。') }
  }
  return <>
    <div className="file-photo" ref={area} onContextMenu={event=>menuFor(event,[
      ...(quote?[{label:'引用图片',icon:Quote,action:quote}]:[]),
      {label:'复制图片',icon:ImageIcon,action:()=>void copyImage(),disabled:!width},
      {label:'放大图片',icon:Plus,action:()=>zoom(1.25),disabled:!width||ratio===5},
      {label:'缩小图片',icon:Minus,action:()=>zoom(.8),disabled:!width||ratio===.02},
      {label:'适应窗口',action:()=>scale(undefined),disabled:!ratio},
      ...actions,
    ])}>
      <img ref={image} alt={name} src={source} onLoad={e=>setWidth(e.currentTarget.naturalWidth)}
        style={ratio ? {width:Math.max(1, Math.round(width*ratio)), maxWidth:'none', maxHeight:'none'}:undefined}
        onError={fail}/>
    </div>
    <div className="file-zoom">
      <IconButton label="缩小图片" size={15} icon={Minus} disabled={!width || ratio===.02} onClick={()=>zoom(.8)}/>
      <button title={ratio?'适应窗口':'原始大小'} onClick={()=>scale(ratio ? undefined : 1)}>
        {ratio ? Math.round(ratio*100)+'%' : '适应窗口'}
      </button>
      <IconButton label="放大图片" size={15} icon={Plus} disabled={!width || ratio===5} onClick={()=>zoom(1.25)}/>
    </div>
  </>
}

// Reports are plain strings, not HTML. Only the headings and lists used by
// our generated briefs receive structure. Preserve the original for copying.
function Report({text}:{text:string}) {
  let cursor=0
  return <article className="file-report" tabIndex={0}>
    {text.split(/\r?\n\s*\r?\n/).map((block,index)=>{
      const start=text.indexOf(block,cursor)
      cursor=start+block.length
      const heading = /^(#{1,3})\s+([^\n]+)$/.exec(block)
      if (heading) {
        const Tag=heading[1].length===1?'h2':'h3'
        return <Tag key={index} data-file-offset={cursor-heading[2].length}>{heading[2]}</Tag>
      }
      const lines = block.split(/\r?\n/)
      if (lines.every(line=>line.startsWith('- '))) {
        let position=start
        return <ul key={index}>{lines.map((line,i)=>{
          position=text.indexOf(line,position)+line.length
          return <li key={i} data-file-offset={position-line.length+2}>{line.slice(2)}</li>
        })}</ul>
      }
      return <p key={index} data-file-offset={start}>{block}</p>
    })}
  </article>
}

export function FileViewer(props:Props) {
  const current=useSyncExternalStore(subscribeFolderFiles,()=>isFolderFileCurrent(props.file))
  if(!current)return <section className="file-viewer" aria-label="文件预览" data-expanded={props.active!==false&&props.expanded}
    inert={props.active===false} onContextMenu={e=>menuFor(e,[{label:'关闭文件预览',icon:X,action:props.close}])}>
    <header className="file-view-bar">
      <FileIcon file={props.file} size={18}/>
      <h2 className="truncate">{props.file.name}</h2>
      <div className="spacer"/>
      {props.expanded&&<IconButton label="还原文件预览" icon={Minimize2} onClick={()=>props.onExpandedChange?.(false)}/>}
      <IconButton label="关闭文件预览" icon={X} onClick={props.close}/>
    </header>
    <div className="file-fallback" role="status"><FileQuestion size={30}/>
      <p>目录关联或原文件已更改。请从会话重新定位引用，或在项目文件中重新打开。</p>
    </div>
  </section>
  return <Viewer key={props.file.id} {...props}/>
}

function Viewer({file,close,initialWeb=false,blob,sourceLabel,onQuote,reveal,edit,expanded:controlled,onExpandedChange,active=true}:Props) {
  const [content,show] = useState<Content>()
  const [localExpanded,setExpanded] = useState(false)
  const expanded=controlled??localExpanded
  function expand(next:boolean) {
    if(next) beforeExpand.current=scroll()?.scrollTop??0
    if(controlled===undefined) setExpanded(next)
    onExpandedChange?.(next)
  }
  const [web,setWeb]=useState(initialWeb)
  const [picking,setPicking]=useState(false)
  const [excerpt,setExcerpt]=useState<ReturnType<typeof selectionIn>>()
  const [missing,setMissing]=useState(false)
  const html=content?.type==='text' && (/\.html?$/i.test(file.name)||file.mime.split(';')[0].toLowerCase()==='text/html')
  function sourceView() {setWeb(false);setPicking(false)}
  const [wrap,changeWrap] = useState(true)
  const report = file.origin !== 'user' && file.text !== undefined && /\.md$/i.test(file.name)
  const [source,setSource] = useState(false)
  const reading = report && !source
  const [copied,notifyCopy] = useState(false)
  const [notice,setNotice] = useState('')
  const panel = useRef<HTMLElement>(null)
  const scroll = () => panel.current?.querySelector<HTMLElement>('.file-plain, .file-report')
  const beforeExpand = useRef(0)
  const positioned = useRef<{token:string;body:HTMLElement}|undefined>(undefined)

  useEffect(()=>{
    let disposed = false
    let url = ''
    fileBlob(file,blob).then(data=>preview(file,data)).then(next=>{
      if (next.type === 'media') url = next.src
      if (disposed) { if (url) URL.revokeObjectURL(url); return }
      show(next)
    }).catch(()=>{
      if (!disposed) show({type:'message',message:'本机无法读取此文件，请重新选择原文件。',missing:true})
    })
    return () => { disposed=true; if(url) URL.revokeObjectURL(url) }
  },[file.id,file.mime,file.text,blob])

  function reset() {
    if(picking) setPicking(false)
    else if(expanded) expand(false)
    else close()
  }

  useEffect(()=>{
    if (!active) { setPicking(false);return }
    function startPick() {
      if (panel.current?.offsetWidth && web) setPicking(true)
    }
    function selection() {
      const body=scroll()
      setExcerpt(body&&content?.type==='text'?selectionIn(body,content.text):undefined)
    }
    function escape(e:KeyboardEvent) {
      if (e.key !== 'Escape' || !panel.current?.offsetWidth || document.querySelector('dialog[open], [role=menu]')) return
      if(!picking&&document.querySelector('.agent-dock[data-open=true]:not([hidden])'))return
      e.preventDefault()
      e.stopImmediatePropagation()
      reset()
    }
    window.addEventListener('keydown',escape,true)
    window.addEventListener('workbench-select-element',startPick)
    document.addEventListener('selectionchange',selection)
    return () => {
      window.removeEventListener('keydown',escape,true)
      window.removeEventListener('workbench-select-element',startPick)
      document.removeEventListener('selectionchange',selection)
    }
  },[active,web,onQuote,picking,expanded,close,content])
  useEffect(()=>{
    if (!copied) return
    const timer = setTimeout(()=>notifyCopy(false),1600)
    return () => clearTimeout(timer)
  },[copied])
  useLayoutEffect(()=>{
    const body = scroll()
    if (!expanded && body) body.scrollTop = beforeExpand.current
  },[expanded])
  useLayoutEffect(()=>{
    if(!reveal)return
    setPicking(false)
    setWeb(!!reveal.selector&&!!html)
    setExcerpt(undefined)
  },[reveal?.token,html])
  useLayoutEffect(()=>{
    setMissing(false)
    if(!active||content?.type!=='text'||!reveal||web)return
    if(reveal.selector) {
      if(!html)setMissing(true)
      return
    }
    const root=scroll()
    if(!root||!reveal.text&&!reveal.position)return
    const range=sourceRange(root,content.text,reveal)
    if(range)return markRange(root,range,()=>{
      if(positioned.current?.token===reveal.token&&positioned.current.body===root)return false
      positioned.current={token:reveal.token,body:root}
      return true
    })
    // A raw Markdown quote may include syntax hidden in the reading view.
    if(reading&&positioned.current?.token!==reveal.token&&sourceBounds(content.text,reveal))setSource(true)
    else setMissing(true)
  },[content,active,web,reading,reveal?.token,reveal?.text,reveal?.offset,reveal?.selector,reveal?.position])

  async function download() {
    setNotice('')
    try { await downloadFile(file,blob) }
    catch { setNotice('下载失败，请确认原文件仍可读取。') }
  }
  async function copy() {
    if (content?.type !== 'text') return
    if(await copyText(content.text)) {setNotice('');notifyCopy(true)}
  }
  const fail = () => show(fallback)
  const quote=active?onQuote:undefined
  const image=content?.type==='media' && content.kind==='image'
  const quoteImage=quote && image?()=>quote('图片'):undefined
  const tools:ContextAction[]=[
    {label:'下载文件',icon:Download,action:()=>void download(),disabled:content?.type==='message' && content.missing,separator:true},
    {label:expanded?'还原文件预览':'放大文件预览',icon:expanded?Minimize2:Expand,action:()=>expand(!expanded)},
    {label:'关闭文件预览',icon:X,action:close},
  ]
  function menu():ContextAction[] {
    const choices:ContextAction[]=[]
    if (quoteImage) choices.push({label:'引用图片', icon:Quote,action:quoteImage})
    if(content?.type==='text') {
      if(excerpt && !web) {
        if(quote) choices.push({label:'引用所选文字',icon:Quote,action:()=>quote(excerpt.value,{offset:excerpt.offset})})
        choices.push({label:'复制所选文字',icon:Copy,action:()=>void copyText(excerpt.value)})
      }
      choices.push({label:'复制原文',icon:CodeXml,action:()=>void copy()})
      if(html) choices.push({label:web?'查看原文':'网页预览',icon:web?CodeXml:Globe,action:web?sourceView:()=>setWeb(true)})
      if(web) choices.push({label:'选取元素',icon:SquareDashedMousePointer,action:()=>setPicking(true)})
      if(!web&&!reading) choices.push({label:wrap?'取消自动换行':'自动换行',icon:WrapText,action:()=>changeWrap(!wrap)})
      if(report) choices.push({label:reading?'查看 Markdown 原文':'阅读模式',icon:reading?CodeXml:BookOpen,action:()=>setSource(!source)})
    }
    choices.push({label:'复制文件名',icon:Copy,action:()=>void copyText(file.name)})
    return [...choices,...tools]
  }
  return <section ref={panel} className="file-viewer" aria-label="文件预览" data-expanded={active&&expanded}
    data-web={active&&web} data-picking={active&&picking} inert={!active} onContextMenu={e=>menuFor(e,active?menu():[])}>
    <header className="file-view-bar">
      <FileIcon file={file} size={18}/>
      <h2 className="truncate" title={file.name}>{file.name}</h2>
      <div className="spacer"/>
      {edit&&content?.type==='text'&&<button className="mod-button" onClick={edit}><CodeXml size={15}/>编辑</button>}
      <IconButton label="下载文件" icon={Download} size={16} onClick={download}
        disabled={content?.type==='message' && content.missing}/>
      <IconButton label={expanded?'还原文件预览':'放大文件预览'} icon={expanded?Minimize2:Expand}
        size={16} onClick={()=>expand(!expanded)}/>
      <IconButton label="关闭文件预览" icon={X} onClick={close}/>
    </header>
    <div className="file-info-bar">
      <span>{sourceLabel || (blob||file.folder ? '项目文件' : file.resource==='delivery-files'?'交付文件':origins[file.origin])}</span><span>{fileSize(file.size)}</span>
      <span className="truncate" title={file.path || file.name}>{file.path || file.mime}</span>
      <span className="spacer"/>
      {quoteImage && <button className="file-quote" onClick={quoteImage}><Quote size={14}/>引用图片</button>}
      {quote && excerpt && !web && <button className="file-quote" aria-label="引用所选文字"
        onMouseDown={e=>e.preventDefault()} onClick={()=>quote(excerpt.value,{offset:excerpt.offset})}><Quote size={14}/>引用所选文字</button>}
      {content?.type==='text' && <>
        {html && <button className="file-web-button" onClick={web?sourceView:()=>setWeb(true)}>
          {web?<CodeXml size={14}/>:<Globe size={14}/>}{web?'查看原文':'网页预览'}
        </button>}
        {web&&<ElementPicker picking={picking} copy={!quote} choose={()=>setPicking(!picking)}/>}
        {report && <IconButton label={reading?'查看 Markdown 原文':'阅读模式'} icon={reading?CodeXml:BookOpen} size={15}
          onClick={()=>setSource(!source)}/>}
        {!reading && !web && <IconButton label="自动换行" icon={WrapText} size={15} aria-pressed={wrap} onClick={()=>changeWrap(!wrap)}/>} 
        <IconButton label={copied?'已复制':content.truncated?'复制预览内容':'复制文本'} icon={copied?Check:Copy}
          size={15} onClick={copy}/>
      </>}
    </div>
    {notice && <p className="file-note" role="alert">{notice}</p>}
    {previousFolderPath(file)&&<p className="file-note" role="status">已核对原文，文件现位于「{file.path}」。</p>}
    {missing && <p className="file-note" role="status">{reveal?.position?
      '文件预览中没有这个行号或列号。':'无法定位引用原文，文件内容可能已更改或存在多处匹配。'}</p>}
    {!content && <div className="file-fallback" role="status">正在读取文件…</div>}
    {content?.type==='message' && <div className="file-fallback" role="status">
      <FileQuestion size={34}/><p>{content.message}</p>
      {!content.missing && <button onClick={download}>下载原文件</button>}
    </div>}
    {content?.type==='text' && <>
      {content.truncated && <p className="file-note">当前显示前 1 MB，下载后可查看全文。</p>}
      {web && html ? <StaticPage html={content.text} picking={picking} active={active} setPicking={setPicking}
        onQuote={quote} reveal={reveal} actions={tools} escape={reset} showSource={sourceView}/> : reading ? <Report text={content.text}/> :
        <pre tabIndex={0} className={'file-plain' + (wrap?' wrapped':'')}>{content.text}</pre>}
    </>}
    {content?.type==='pdf' && <Suspense fallback={<span className="file-note" role="status">正在打开 PDF…</span>}>
      <PdfView blob={content.data} name={file.name} active={active} actions={tools} quote={quote} reveal={reveal}/>
    </Suspense>}
    {content?.type==='media' && <>
      {content.kind==='image' && <ImageView source={content.src} name={file.name} fail={fail} actions={tools} error={setNotice} quote={quoteImage}/>}
      {content.kind==='audio' && <div className="file-sound">
        <FileIcon file={file} size={46}/>
        <audio aria-label={file.name} controls preload="metadata" src={content.src} onError={fail}/>
      </div>}
      {content.kind==='video' && <video className="file-movie" controls playsInline preload="metadata"
        aria-label={file.name} src={content.src} onError={fail}/>}
    </>}
  </section>
}

