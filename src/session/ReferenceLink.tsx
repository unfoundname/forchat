import { CornerUpLeft } from 'lucide-react'
import type { Draft, ReferenceOrigin } from './origins'

type Quote=Partial<Pick<Draft,'reference'|'referenceText'|'referenceOrigin'|'citedAttachmentId'>>
export function ReferenceLink({quote,locate,compact=false}:{
  quote:Quote; locate:(origin:ReferenceOrigin,text?:string)=>void; compact?:boolean
}) {
  const origin=quote.referenceOrigin??(quote.citedAttachmentId?{kind:'file',fileId:quote.citedAttachmentId}:undefined)
  const label=<span className={compact?'truncate':undefined} title={quote.referenceText||quote.reference}>{quote.reference}</span>
  if(!origin)return label
  return <button className="reference-link" aria-label="定位引用来源" title="定位引用来源"
    onClick={()=>locate(origin,quote.referenceText)}>{label}<CornerUpLeft size={13}/></button>
}

export function clearReference(draft:Draft):Draft {
  return {...draft,source:draft.revise,reference:'',referenceText:undefined,citedAttachmentId:undefined,referenceOrigin:undefined}
}
