import {useCallback,useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react'
import {AlertCircle,Check,FileCode2,FolderOpen,GitBranch,Save,Search,TextWrap} from 'lucide-react'
import {basicSetup} from 'codemirror'
import {EditorState,Compartment,Text,type Extension} from '@codemirror/state'
import {EditorView,keymap} from '@codemirror/view'
import {indentWithTab} from '@codemirror/commands'
import {HighlightStyle,syntaxHighlighting} from '@codemirror/language'
import {tags} from '@lezer/highlight'
import {openSearchPanel,search} from '@codemirror/search'
import {MergeView} from '@codemirror/merge'
import {oneDark} from '@codemirror/theme-one-dark'
import {IconButton,Dialog} from '../../shared/ui'
import {useAutoRefresh} from '../useAutoRefresh'
import {ApiError,errorText,get,post} from '../api'
import {languageFor} from './languages'
import {authority,workspaceURL,type WorkerSpace} from './workspace'
import './development.css'

type Model={path:string;text:string;revision:string;encoding:string;eol:string;size:number}
type Props={project:string;space?:WorkerSpace;path:string;active:boolean;dirty:(value:boolean)=>void;files:()=>void;git:()=>void
  line?:number;onSaved:()=>void}
const translate=EditorState.phrases.of({
  'Find':'查找','Replace':'替换','next':'下一个','previous':'上一个','all':'全部','replace':'替换',
  'replace all':'全部替换','match case':'区分大小写','by word':'全字匹配','regexp':'正则','close':'关闭',
  'Go to line':'跳转到行','go':'转到','current match':'当前匹配','on line':'行','fold line':'折叠',
  'unfold line':'展开','Toggle fold':'切换折叠',
})
const daylight=syntaxHighlighting(HighlightStyle.define([
  {tag:[tags.keyword,tags.modifier,tags.controlKeyword],color:'#7951ac'},
  {tag:[tags.name,tags.propertyName,tags.attributeName],color:'#245785'},
  {tag:[tags.string,tags.special(tags.string),tags.regexp],color:'#22674c'},
  {tag:[tags.number,tags.bool,tags.constant(tags.name)],color:'#a44726'},
  {tag:[tags.typeName,tags.className,tags.tagName],color:'#097780'},
  {tag:[tags.comment,tags.meta],color:'#78808a'},
  {tag:[tags.function(tags.variableName)],color:'#844829'},
  {tag:[tags.heading,tags.strong],fontWeight:'600'},
  {tag:tags.link,textDecoration:'underline'},
]))
const dark=()=>document.documentElement.dataset.theme==='dark'?oneDark:daylight
const typeface=EditorView.theme({
  '&':{height:'100%',color:'var(--ink)',backgroundColor:'var(--paper)',fontSize:'14px'},
  '&.cm-focused':{outline:'none'},
  '.cm-scroller':{overflow:'auto',fontFamily:'Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace',lineHeight:'1.64'},
  '.cm-content':{padding:'8px 0 56px',minHeight:'100%',caretColor:'var(--ink)'},
  '.cm-lineNumbers .cm-gutterElement':{paddingLeft:'11px'},
  '.cm-line':{padding:'0 8px'},'.cm-cursor':{borderLeftColor:'var(--ink)'},
  '.cm-gutters':{borderRight:'none',background:'var(--paper)',color:'var(--muted)'},
  '.cm-activeLine, .cm-activeLineGutter':{background:'var(--tone)'},
  '.cm-panels':{background:'var(--base)',color:'var(--ink)',border:'none'},
})
function Diff({current,disk}:{current:string;disk:string}){
  const root=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if(!root.current)return
    const extensions=[dark(),typeface,EditorView.lineWrapping,EditorState.readOnly.of(true),EditorView.editable.of(false)]
    const view=new MergeView({a:{doc:disk,extensions},b:{doc:current,extensions},parent:root.current,gutter:true})
    return ()=>view.destroy()
  },[disk,current])
  return <div className="dev-compare" ref={root}/>
}

export default function CodeEditor({project,space,path,active,dirty,files,git,onSaved,line}:Props) {
  const url=workspaceURL(project,space)+'document'
  const locked=!!space&&!space.canWrite
  const [base,set]=useState<Model>()
  const [incoming,conflict]=useState<Model>()
  const [compare,review]=useState(false)
  const [warning,warn]=useState('')
  const [wrapping,wrap]=useState(false)
  const [changed,change]=useState(false)
  const [saved,confirm]=useState(false)
  const [position,locate]=useState([1,1])
  const [saving,lock]=useState(false)
  const [language,name]=useState('纯文本')
  const root=useRef<HTMLDivElement>(null)
  const view=useRef<EditorView|null>(null)
  const cache=useRef<EditorState|null>(null)
  const original=useRef<Text|null>(null)
  const revision=useRef<Model|undefined>(undefined)
  const pending=useRef<AbortController|undefined>(undefined)
  const writing=useRef(false)
  const theme=useMemo(()=>new Compartment(),[])
  const lines=useMemo(()=>new Compartment(),[])
  const syntax=useMemo(()=>new Compartment(),[])
  const access=useMemo(()=>[EditorState.readOnly.of(locked),EditorView.editable.of(!locked),
    EditorView.contentAttributes.of({'aria-readonly':String(locked)})],[locked])
  const permission=useMemo(()=>new Compartment(),[])
  const command=useRef<()=>void>(()=>{})
  const notify=useRef(dirty)
  notify.current=dirty
  const updateDirty=useCallback((next:boolean)=>{
    change(next)
    notify.current(next)
    if(next)confirm(false)
  },[])
  function load(model:Model,reset:boolean) {
    original.current=Text.of(model.text.split('\n'))
    revision.current=model
    if(reset){
      const editor=view.current
      if(editor){
        const anchor=Math.min(editor.state.selection.main.head,model.text.length)
        const top=editor.scrollDOM.scrollTop
        editor.dispatch({changes:{from:0,to:editor.state.doc.length,insert:model.text},selection:{anchor}})
        editor.scrollDOM.scrollTop=top
      }else cache.current=null
    }
    set(model);conflict(undefined);review(false);warn('')
    const editing=view.current?.state.doc??cache.current?.doc
    updateDirty(!!editing&&!original.current.eq(editing))
  }
  async function check(force=false) {
    if(pending.current||writing.current||!active||document.hidden)return
    const controller=pending.current=new AbortController()
    const known=force?'':revision.current?.revision
    try{
      const query=new URLSearchParams({path,...known?{revision:known}:{}})
      const model=await get<Model&{unchanged?:boolean}>(url+'?'+query,controller.signal)
      if(controller.signal.aborted||model.path!==path)return
      if(model.unchanged||revision.current&&model.revision===revision.current.revision){conflict(undefined);review(false);warn('');return}
      if(typeof model.text!=='string'||!model.revision)throw Error('文件读取不完整。')
      const live=view.current?.state.doc??cache.current?.doc
      if(revision.current&&live&&!original.current?.eq(live)&&!live.eq(Text.of(model.text.split('\n')))){
        conflict(model)
      }else if(!revision.current||model.revision!==revision.current.revision){
        load(model,true);confirm(false)
      }
    }catch(e){if(!controller.signal.aborted)warn(errorText(e))}
    finally{if(pending.current===controller)pending.current=undefined}
  }
  useEffect(()=>{
    if(active)void check()
    return ()=>{pending.current?.abort();pending.current=undefined}
  },[active,path,url])
  useAutoRefresh(()=>check(),4000,active&&!compare,url+path)
  async function save(expected?:string){
    const model=revision.current,editor=view.current
    if(!model||!editor||writing.current||locked)return
    if(!expected&&incoming){review(true);return}
    if(!expected&&original.current?.eq(editor.state.doc))return
    pending.current?.abort();pending.current=undefined
    writing.current=true;lock(true);warn('')
    let stale=false
    try{
      const text=editor.state.doc.toString()
      const result=await post<Model>(url,{action:'save',path,revision:expected??model.revision,text,...authority(space)})
      if(result.path!==path||result.text!==text||!result.revision)throw Error('服务端未确认本次保存。')
      load(result,false);confirm(view.current?.state.doc.toString()===text);onSaved()
    }catch(e){
      stale=e instanceof ApiError&&e.status===409
      warn(errorText(e));review(false)
    }finally{writing.current=false;lock(false)}
    if(stale)await check(true)
  }
  command.current=()=>void save()
  const loaded=!!base
  useLayoutEffect(()=>{
    if(!loaded||!root.current||!revision.current)return
    const state=cache.current??EditorState.create({doc:revision.current.text,extensions:[
      basicSetup,theme.of(dark()),typeface,lines.of(wrapping?EditorView.lineWrapping:[]),syntax.of([]),translate,search({top:true}),
      keymap.of([{key:'Mod-s',run:()=>{command.current();return true}},indentWithTab]),
      EditorState.tabSize.of(2),
      permission.of(access),
      EditorView.contentAttributes.of({'aria-label':'编辑 '+path,spellcheck:'false','aria-multiline':'true'}),
      EditorView.updateListener.of(u=>{
        if(u.docChanged)updateDirty(!original.current?.eq(u.state.doc))
        if(u.docChanged||u.selectionSet){
          const head=u.state.selection.main.head,current=u.state.doc.lineAt(head)
          locate([current.number,head-current.from+1])
        }
      }),
    ]})
    const editor=view.current=new EditorView({state,parent:root.current})
    const observer=new MutationObserver(()=>editor.dispatch({effects:theme.reconfigure(dark())}))
    observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']})
    let current=true
    void languageFor(path).then(([label,extension]:[string,Extension])=>{
      if(!current)return
      name(label);editor.dispatch({effects:syntax.reconfigure(extension)})
    }).catch(()=>{if(current)name('纯文本')})
    return ()=>{current=false;observer.disconnect();cache.current=editor.state;editor.destroy();view.current=null}
  },[loaded,path,theme,lines,syntax,updateDirty])
  useLayoutEffect(()=>{
    view.current?.dispatch({effects:permission.reconfigure(access)})
  },[access,loaded,permission])
  useLayoutEffect(()=>{
    if(active&&view.current){
      const editor=view.current
      editor.requestMeasure()
      if(line&&line>0&&line<=editor.state.doc.lines){
        const anchor=editor.state.doc.line(line).from
        editor.dispatch({selection:{anchor},scrollIntoView:true})
      }
      editor.focus()
    }
  },[active,loaded,line])
  function toggle(){
    wrap(!wrapping)
    view.current?.dispatch({effects:lines.reconfigure(wrapping?[]:EditorView.lineWrapping)})
  }
  return <section className="dev-pane dev-editor" aria-label="代码编辑器">
    <header className="dev-toolbar">
      <IconButton label="在目录中查看" icon={FolderOpen} onClick={files}/>
      <span className="dev-file-path truncate" title={path}>{path}</span>
      {changed&&<span className="dev-dot" aria-label="有未保存修改"/>}
      <IconButton label="查找与替换" icon={Search} disabled={!loaded} onClick={()=>view.current&&openSearchPanel(view.current)}/>
      <IconButton label="自动换行" icon={TextWrap} disabled={!loaded} aria-pressed={wrapping} onClick={toggle}/>
      <IconButton label="查看 Git 变更" icon={GitBranch} onClick={git}/>
      <button className={'mod-button'+(changed?' primary':'')} title="保存 · Ctrl+S"
        aria-label="保存文件" disabled={!changed||saving||locked} onClick={()=>void save()}>
        {saved?<Check size={15}/>:<Save size={15}/>}{locked?'只读':saving?'保存中':saved?'已保存':'保存'}</button>
    </header>
    {incoming?<div className="dev-conflict" role="alert"><AlertCircle size={16}/>磁盘上的文件已改变，编辑内容已保留。
      <button className="mod-button" onClick={()=>review(true)}>比较版本</button></div>:
      warning&&<p className="dev-error" role="alert">{warning}</p>}
    {!loaded&&!warning&&<p className="dev-muted">正在读取文件…</p>}
    <div className="dev-code" ref={root}/>
    {base&&<footer className="dev-status"><FileCode2 size={13}/>{language}<span className="spacer"/>
      <span>行 {position[0]}，列 {position[1]}</span><span>{base.encoding}</span><span>{base.eol}</span></footer>}
    {compare&&incoming&&<Dialog label="比较磁盘与编辑内容" dismiss={()=>review(false)} className="dev-dialog dev-merge-dialog">
      <div className="dev-diff-titles"><b>磁盘版本</b><b>我的编辑</b></div>
      <Diff disk={incoming.text} current={view.current?.state.doc.toString()??''}/>
      <footer>
        <button className="mod-button" disabled={saving} onClick={()=>review(false)}>继续编辑</button>
        <button className="mod-button" disabled={saving} onClick={()=>load(incoming,true)}>采用磁盘版本</button>
        <button className="mod-button primary" disabled={saving||locked} onClick={()=>void save(incoming.revision)}>用我的编辑覆盖</button>
      </footer>
    </Dialog>}
  </section>
}
