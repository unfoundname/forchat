import {useState} from 'react'
import {Check,Copy,SquareDashedMousePointer,X} from 'lucide-react'
import {Dialog,IconButton} from '../../shared/ui'
import type {ElementReference} from '../../files/elementProbe'
import './browser.css'

export function ElementCitation({element,remove,disabled}:{element:ElementReference;remove:()=>void;disabled:boolean}){
  const [open,show]=useState(false)
  const [result,note]=useState('')
  const size=element.width+' × '+element.height+' px'
  const label=element.label||element.selector
  async function copy(){
    try{await navigator.clipboard.writeText(element.selector);note('已复制定位路径')}
    catch{note('无法访问剪贴板，可手动选择下方文字。')}
  }
  return <div className="ref-line fc-pick-ref">
    <button className="fc-pick-title" aria-label="查看元素引用" title={element.source+' · '+element.selector}
      onClick={()=>{show(true);note('')}}>
      <SquareDashedMousePointer size={16}/>
      <b>{element.tag}</b><span className="truncate">{label}</span><small>{size}</small>
    </button>
    <IconButton label="取消引用" icon={X} size={14} disabled={disabled} onClick={remove}/>
    {open&&<Dialog className="fc-pick-dialog" label="网页元素引用" dismiss={()=>show(false)}>
      <dl>
        <dt>来源</dt><dd>{element.source}</dd>
        <dt>元素</dt><dd>{element.tag}{element.label&&' · '+element.label}</dd>
        <dt>定位</dt><dd><code>{element.selector}</code></dd>
        <dt>尺寸</dt><dd>{size}</dd>
        <dt>视口位置</dt><dd>({element.x}, {element.y}) · {element.viewportWidth} × {element.viewportHeight} px</dd>
        {element.style&&<><dt>样式</dt><dd><code>{element.style}</code></dd></>}
      </dl>
      <footer><span role="status">{result}</span><button className="mod-button" onClick={copy}>
        {result.startsWith('已复制')?<Check size={15}/>:<Copy size={15}/>}复制定位路径</button></footer>
    </Dialog>}
  </div>
}
