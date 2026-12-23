import {memo,useContext,useEffect,useState,type ReactNode} from 'react'
import Markdown,{type Components} from 'react-markdown'
import gfm from 'remark-gfm'
import {ArrowUpRight,Check,Copy,FileText,FolderOpen} from 'lucide-react'
import {copyText,menuFor} from '../../shared/context'
import {ProjectLinks,ReferenceRun} from '../records/ProjectLinks'
import {destination,remarkProjectPaths} from './markdownPaths'
import './messageText.css'

export function MessageLink({raw,children,image}:{raw:string;children:ReactNode;image?:boolean}) {
  const open=useContext(ProjectLinks)
  const runId=useContext(ReferenceRun)
  const target=destination(raw)
  if(target?.external)return <a href={target.external} target="_blank" rel="noopener noreferrer"
    title={target.external} onContextMenu={e=>menuFor(e,[{label:'复制链接',icon:Copy,action:()=>copyText(target.external!)}])}>
    {children}<ArrowUpRight aria-hidden size={12}/>
  </a>
  if(!target?.file||!open)return <>{children}</>
  const {file}=target
  const path=file.path
  const folder=!image&&!/\.\w{1,10}$/.test(path)
  const Icon=folder?FolderOpen:FileText
  const follow=()=>open(file,runId)
  return <button type="button" className="message-path" role="link" title={path} onClick={follow}
    onContextMenu={e=>menuFor(e,[
      {label:folder?'打开目录':'预览文件',icon:Icon,action:follow},
      {label:'复制路径',icon:Copy,action:()=>copyText(path)},
    ])}>{children}</button>
}

export function CodeBlock({code,language}:{code:string;language?:string}) {
  const [copied,set]=useState(false)
  useEffect(()=>{
    if(!copied)return
    const id=window.setTimeout(()=>set(false),1600)
    return ()=>window.clearTimeout(id)
  },[copied])
  const Mark=copied?Check:Copy
  return <div className="message-code">
    <div><span>{language||'代码'}</span><button type="button" aria-label="复制代码"
      onClick={async()=>set(await copyText(code))}><Mark aria-hidden size={14}/>{copied?'已复制':'复制'}</button></div>
    <pre tabIndex={0}><code>{code}</code></pre>
  </div>
}

const components:Components={
  a:({href,children})=><MessageLink raw={href??''}>{children}</MessageLink>,
  // Never let a received message load remote pixels or navigate to local files.
  img:({src,alt})=><MessageLink image raw={typeof src==='string'?src:''}>{alt||'图片'}</MessageLink>,
  pre:({node,children})=>{
    const code=node?.children[0]
    if(code?.type!=='element'||code.tagName!=='code')return <pre>{children}</pre>
    const language=String(code.properties.className??'').match(/language-([^,\s]+)/)?.[1]
    return <CodeBlock code={code.children.map(n=>n.type==='text'?n.value:'').join('').replace(/\n$/,'')} language={language}/>
  },
  table:({children})=><div className="message-table" tabIndex={0}><table>{children}</table></div>,
}
const plugins=[gfm,remarkProjectPaths]

export const MessageText=memo(function MessageText({text}:{text:string}) {
  return <div className="message-text">
    <Markdown remarkPlugins={plugins} components={components}
      urlTransform={value=>destination(value)?value:''}>{text}</Markdown>
  </div>
})
