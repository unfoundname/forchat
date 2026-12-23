import type {ElementDetails} from './elementProbe'

export type FileAnchor={offset?:number;page?:number;selector?:string;element?:ElementDetails}
export type FilePosition={line:number;column?:number;endLine?:number}
export type FileReveal=FileAnchor & {text?:string;token:string;position?:FilePosition}
export type FileQuote=(value:string,anchor?:FileAnchor)=>void

// For Markdown the visible text omits headings, list markers and paragraph
// breaks. Keep offsets in the original string so source and reading modes agree.
function spans(root:HTMLElement) {
  const markdown=root.matches('article.file-report')
  const walker=root.ownerDocument.createTreeWalker(root,NodeFilter.SHOW_TEXT)
  const segments:{node:Text;start:number;end:number;visible:number}[]=[]
  let visible=0
  for(let node=walker.nextNode() as Text|null;node;node=walker.nextNode() as Text|null) {
    const start=markdown?Number(node.parentElement?.dataset.fileOffset):visible
    segments.push({node,start,end:start+node.length,visible})
    visible+=node.length
  }
  return segments
}

export function selectionIn(root:HTMLElement,original?:string) {
  const selection=root.ownerDocument.getSelection()
  if(!selection?.rangeCount||selection.isCollapsed)return
  const range=selection.getRangeAt(0)
  if(!root.contains(range.commonAncestorContainer))return
  const raw=range.toString()
  const trimmed=raw.trim()
  if(!trimmed)return
  const leading=raw.length-raw.trimStart().length
  // Most drag updates stay inside one text node. Avoid walking a long report
  // or allocating its entire prefix on every selectionchange.
  if(original!==undefined&&range.startContainer===range.endContainer&&range.startContainer.nodeType===Node.TEXT_NODE) {
    const base=Number(range.startContainer.parentElement?.dataset.fileOffset??0)
    return {value:trimmed,offset:base+range.startOffset+leading}
  }
  const before=range.cloneRange()
  before.selectNodeContents(root)
  before.setEnd(range.startContainer,range.startOffset)
  const prefix=before.toString().length
  const from=prefix+leading
  const to=prefix+raw.trimEnd().length
  const nodes=spans(root)
  const first=nodes.find(s=>s.visible+s.node.length>from)
  const last=nodes.find(s=>s.visible+s.node.length>=to)
  if(!first||!last)return
  const offset=first.start+from-first.visible
  const end=last.start+to-last.visible
  const value=original===undefined?trimmed:original.slice(offset,end)
  return {value,offset}
}

function lineBounds(text:string,{line,column=1,endLine=line}:FilePosition) {
  if(![line,column,endLine].every(Number.isSafeInteger)||line<1||endLine<line||column<1)return
  let start=0
  for(let i=1;i<line;i++) {
    start=text.indexOf('\n',start)+1
    if(!start)return
  }
  let end=start
  for(let i=line;i<=endLine;i++) {
    const next=text.indexOf('\n',end)
    if(next<0&&i!==endLine)return
    end=i===endLine?(next<0?text.length:next):next+1
  }
  if(text[end-1]==='\r')end--
  start+=column-1
  if(start<end)return {start,end}
}

export function sourceBounds(original:string,reveal:FileReveal) {
  if(reveal.position)return lineBounds(original,reveal.position)
  const {text,offset}=reveal
  if(typeof text!=='string'||!text)return
  const start=offset??original.indexOf(text)
  if(!Number.isSafeInteger(start)||start<0||!original.startsWith(text,start))return
  // A legacy quote has no offset. Do not guess between repeated paragraphs.
  if(offset===undefined&&original.indexOf(text,start+1)!==-1)return
  return {start,end:start+text.length}
}

export function sourceRange(root:HTMLElement,original:string,reveal:FileReveal) {
  const bounds=sourceBounds(original,reveal)
  if(!bounds)return
  const {start,end}=bounds
  const nodes=spans(root)
  const first=nodes.find(s=>s.start<=start&&s.end>start)
  const last=nodes.find(s=>s.start<end&&s.end>=end)
  if(!first||!last)return
  const range=root.ownerDocument.createRange()
  range.setStart(first.node,start-first.start)
  range.setEnd(last.node,end-last.start)
  return range
}

// Split panes can rewrap many screens of text at once. Follow a reference
// across resizes only until the reader scrolls away.
export function followReadingPoint(root:HTMLElement,align:()=>void) {
  let top=root.scrollTop,width=root.clientWidth,height=root.clientHeight
  const resized=()=>width!==root.clientWidth||height!==root.clientHeight
  const unpin=()=>{if(!resized()&&Math.abs(root.scrollTop-top)>1)stop()}
  const observer=new ResizeObserver(()=>{
    if(!resized()||!root.clientWidth||!root.clientHeight)return
    align()
    top=root.scrollTop
    width=root.clientWidth
    height=root.clientHeight
  })
  function stop(){
    observer.disconnect()
    root.removeEventListener('scroll',unpin)
  }
  root.addEventListener('scroll',unpin,{passive:true})
  observer.observe(root)
  return stop
}

// Highlight without stealing the composer's focus or changing the user's selection.
export function markRange(root:HTMLElement,range:Range,jump:()=>boolean) {
  const win=root.ownerDocument.defaultView
  if(!win)return
  const registry=win.CSS.highlights
  const key='file-source'
  const highlight=registry&&(registry.get(key)??new win.Highlight())
  if(highlight) {
    highlight.add(range)
    registry.set(key,highlight)
  }
  let stop:(()=>void)|undefined
  function center() {
    if(root===root.ownerDocument.body) {
      range.startContainer.parentElement?.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})
      const first=range.getClientRects()[0]
      if(first)win!.scrollBy({top:first.top-win!.innerHeight*.38,behavior:'instant'})
      return
    }
    const box=root.getBoundingClientRect()
    const first=range.getClientRects()[0]
    if(!first)return
    root.scrollBy({top:first.top-box.top-root.clientHeight*.38,
      left:first.left<box.left||first.right>box.right?first.left-box.left-24:0,behavior:'instant'})
    return true
  }
  const frame=requestAnimationFrame(()=>{
    if(!root.isConnected||!jump())return
    if(center())stop=followReadingPoint(root,center)
  })
  return ()=>{
    cancelAnimationFrame(frame)
    stop?.()
    highlight?.delete(range)
    if(highlight&&!highlight.size)registry.delete(key)
  }
}
