import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Minus, Plus, Quote } from 'lucide-react'
import { getDocument, PDFWorker, type PDFDocumentProxy, type RenderTask } from 'pdfjs-dist'
import PdfRenderer from 'pdfjs-dist/build/pdf.worker.min.mjs?worker&inline'
import { IconButton } from '../shared/ui'
import { menuFor, type ContextAction } from '../shared/context'
import type { FileQuote, FileReveal } from './fileAnchors'

type Props = {
  blob:Blob
  name:string
  active:boolean
  actions:ContextAction[]
  quote?:FileQuote
  reveal?:FileReveal
}

// Only the bundled PDF.js code runs inside this worker. Input travels as bytes;
// neither the browser's PDF plugin nor a document-managed scripting layer is used.
export function PdfView({blob,name,active,actions,quote,reveal}:Props) {
  const [document,loaded]=useState<PDFDocumentProxy>()
  const [page,jump]=useState(1)
  const [zoom,scale]=useState(100)
  const [width,measure]=useState(0)
  const [error,failed]=useState('')
  const [drawing,draw]=useState(true)
  const sheet=useRef<HTMLCanvasElement>(null)
  const area=useRef<HTMLDivElement>(null)
  useEffect(()=>{
    let disposed=false
    let clean=()=>{}
    let task:ReturnType<typeof getDocument> | undefined
    async function load() {
      const data=await blob.arrayBuffer()
      if(disposed)return
      // Build the local worker as an inline classic bundle. File URLs cannot
      // load Blob-backed ES modules in Chromium's opaque file origin.
      const thread=new PdfRenderer()
      const worker=PDFWorker.create({port:thread})
      clean=()=>{
        worker.destroy()
        thread.terminate()
      }
      thread.onerror=()=>{if(!disposed)failed('无法启动 PDF 阅读器，请下载文件后查看。')}
      task=getDocument({data,worker,useWorkerFetch:false,useWasm:false,enableXfa:false,
        useSystemFonts:true,disableWorkerRendering:true,maxImageSize:40_000_000})
      const pdf=await task.promise
      if(!disposed) loaded(pdf)
    }
    load().catch(reason=>{
      if(disposed)return
      failed(reason?.name==='PasswordException'?'文件已加密，请下载后使用密码打开。':'无法读取 PDF，请检查文件是否完整。')
    })
    return ()=>{
      disposed=true
      if(task)void task.destroy().then(clean,clean)
      else clean()
    }
  },[blob])
  useEffect(()=>{
    const frame=area.current
    if(!frame)return
    const observer=new ResizeObserver(([entry])=>measure(Math.floor(entry.contentRect.width)))
    observer.observe(frame)
    return ()=>observer.disconnect()
  },[])
  useEffect(()=>{
    if(!document || !width || !active)return
    let disposed=false
    let task:RenderTask | undefined
    draw(true)
    document.getPage(page).then(async current=>{
      const canvas=sheet.current
      if(disposed || !canvas)return
      const unit=current.getViewport({scale:1})
      const factor=Math.max(1,width-20)/unit.width*zoom/100
      const view=current.getViewport({scale:factor})
      const pixels=Math.min(window.devicePixelRatio || 1,2,8192/Math.max(view.width,view.height),
        Math.sqrt(16_000_000/(view.width*view.height)))
      canvas.width=Math.ceil(view.width*pixels)
      canvas.height=Math.ceil(view.height*pixels)
      canvas.style.width=view.width+'px'
      canvas.style.height=view.height+'px'
      task=current.render({canvas,viewport:view,transform:[pixels,0,0,pixels,0,0]})
      await task.promise
      if(!disposed)draw(false)
    }).catch(()=>{if(!disposed)failed('无法绘制当前 PDF 页面，请下载原文件查看。')})
    return ()=>{disposed=true;task?.cancel()}
  },[document,width,zoom,page,active])
  useEffect(()=>{area.current?.scrollTo(0,0)},[page])
  const count=document?.numPages??0
  const target=reveal?.page
  const missing=!!count&&target!==undefined&&(!Number.isInteger(target)||target<1||target>count)
  useEffect(()=>{
    if(!count||missing||target===undefined)return
    jump(target)
    area.current?.scrollTo(0,0)
  },[count,missing,target,reveal?.token])
  const choices:ContextAction[]=[
    {label:'上一页',icon:ChevronLeft,disabled:page===1,action:()=>jump(page-1)},
    {label:'下一页',icon:ChevronRight,disabled:page>=count,action:()=>jump(page+1)},
    {label:'缩小 PDF',icon:Minus,disabled:zoom<=50,action:()=>scale(zoom-25)},
    {label:'放大 PDF',icon:Plus,disabled:zoom>=300,action:()=>scale(zoom+25)},
  ]
  if(error)return <div className="file-fallback" role="alert">{error}
    <button onClick={actions[0].action}>下载原文件</button>
  </div>
  return <div className="file-pdf" aria-label={name}
    onContextMenu={e=>menuFor(e,[
      ...(quote?[{label:'引用当前页',icon:Quote,action:()=>quote('第 '+page+' 页',{page}),disabled:!count||drawing}]:[]),
      ...choices,{label:'适应宽度',action:()=>scale(100)},...actions,
    ])}>
    {missing&&<p className="file-note" role="status">无法定位引用页，当前文件只有 {count} 页。</p>}
    <div className="pdf-surface" ref={area} tabIndex={0} onKeyDown={e=>{
      if(!active)return
      if(e.key==='ArrowLeft' && page>1)jump(page-1)
      if(e.key==='ArrowRight' && page<count)jump(page+1)
    }}>
      <canvas ref={sheet} aria-label={'PDF 第 '+page+' 页'} hidden={!document}/>
      {drawing && <span role="status">正在绘制页面…</span>}
    </div>
    <div className="file-zoom">
      <IconButton label="上一页" icon={ChevronLeft} size={16} disabled={page===1} onClick={()=>jump(page-1)}/>
      <span aria-live="polite">{page} / {count}</span>
      <IconButton label="下一页" icon={ChevronRight} size={16} disabled={page>=count} onClick={()=>jump(page+1)}/>
      <IconButton label="缩小 PDF" icon={Minus} size={15} disabled={zoom<=50} onClick={()=>scale(zoom-25)}/>
      <button title="适应宽度" onClick={()=>scale(100)}>{zoom}%</button>
      <IconButton label="放大 PDF" icon={Plus} size={15} disabled={zoom>=300} onClick={()=>scale(zoom+25)}/>
    </div>
  </div>
}

