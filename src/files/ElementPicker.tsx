import {SquareDashedMousePointer} from 'lucide-react'
import {IconButton} from '../shared/ui'

export const pickHint='点击引用元素 · ↑ 选父元素 · ↓ 返回 · Esc 退出'

export function ElementPicker({picking,disabled,choose,copy=false}:{
  picking:boolean;disabled?:boolean;choose:()=>void;copy?:boolean
}){
  const label=picking?'取消选取':'选取元素'
  const hint=disabled?'等待网页就绪':picking?pickHint:copy?'点选后复制元素信息':'选取元素并引用到当前会话'
  return <IconButton label={label} className="fc-element-action" icon={SquareDashedMousePointer} size={17}
    disabled={disabled} title={label+' · '+hint} aria-pressed={picking} onClick={choose}/>
}
