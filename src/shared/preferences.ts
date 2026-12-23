import { useEffect, useMemo, useState, useSyncExternalStore, type SetStateAction } from 'react'
import { watchField } from './editCopies'
import { isForChat } from '../forchat/mode'
export { hasPendingConflict, isAttachmentInUse, revealConflict } from './editCopies'

// Multiple workspaces may edit the same session or repository. They share
// the persisted record, while layout, scroll and navigation stay per tab.
const entries = new Map<string,ReturnType<typeof createEntry<unknown>>>()
function createEntry<T>(key:string,initial:T,name:string) {
  let value=initial
  const valid=(v:unknown)=>!isForChat()||isViewPreference(name,v)
  let invalid=false
  try {
    const stored=localStorage.getItem(key)
    if(stored!==null){
      const data=JSON.parse(stored)
      if(valid(data))value=data
      else invalid=true
    }
  } catch { invalid=true }
  const notify=new Set<()=>void>()
  const persist=__FORCHAT_HOST__||isForChat()?undefined:watchField({
    name:key.slice('workbench.v1.'.length),initial:JSON.stringify(initial),
    raw:()=>JSON.stringify(value),
    apply(raw){
      if(raw===JSON.stringify(value))return
      try {value=JSON.parse(raw)} catch {return}
      notify.forEach(listener=>listener())
    },
  })
  let initialized=false
  function subscribe(listener:()=>void) {
    if(!initialized) {
      initialized=true
      try {
        if(invalid||localStorage.getItem(key)===null)localStorage.setItem(key,JSON.stringify(initial))
      } catch { /* Keep defaults in memory in a read-only window. */ }
    }
    notify.add(listener)
    return ()=>{notify.delete(listener)}
  }
  function save(change:SetStateAction<T>) {
    const next=typeof change==='function'?(change as (prev:T)=>T)(value):change
    if(Object.is(next,value))return
    if(!valid(next))throw Error('拒绝将非界面数据保存为显示偏好。')
    value=next
    try {
      if(persist)persist()
      else localStorage.setItem(key,JSON.stringify(value))
    }
    catch {
      window.dispatchEvent(new CustomEvent('workbench:clipboard-notice',{detail:'本地存储不可用，当前更改仅在本窗口保留。'}))
    }
    notify.forEach(listener=>listener())
  }
  return {read:()=>value,subscribe,save}
}

export function usePreference<T>(name:string,initial:T) {
  if(isForChat()&&!isViewPreference(name,initial))throw Error('工作台只允许持久化界面偏好。')
  const key=(__FORCHAT_HOST__||isForChat()?'forchat.ui.v1.':'workbench.v1.')+name
  const entry=useMemo(()=>{
    if(!entries.has(key))entries.set(key,createEntry<unknown>(key,initial,name))
    return entries.get(key)! as ReturnType<typeof createEntry<T>>
  },[key])
  const value=useSyncExternalStore(entry.subscribe,entry.read)
  return [value,entry.save] as const
}

function isViewPreference(name:string,value:unknown) {
  const identifier=(v:unknown)=>typeof v==='string'&&/^[A-Za-z0-9_:.\-]{1,200}$/.test(v)
  const map=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v)
  if(name==='theme')return value==='light'||value==='dark'||value==='system'
  if(name==='density')return value==='compact'||value==='standard'||value==='relaxed'
  if(name==='dispatch-height')return typeof value==='number'&&Number.isFinite(value)&&value>=25&&value<=82
  if(name==='usage-columns')return Array.isArray(value)&&value.length<=4&&new Set(value).size===value.length&&
    value.every(c=>['id','requests','tokens','cost'].includes(c))
  if(name==='usage-widths')return map(value)&&Object.entries(value).every(([name,width])=>
    ['name','id','requests','tokens','rate','cost'].includes(name)&&typeof width==='number'&&Number.isFinite(width)&&width>=64&&width<=540)
  if(name==='perspective')return value==='task'||value==='worker'
  if(name==='sidebar-folded'||name==='reduced-motion')return typeof value==='boolean'
  if(name==='collapsed')return Array.isArray(value)&&value.every(identifier)
  if(['inspector-width','preview-width','changes-width'].includes(name)||
     name.startsWith('project-split.')&&identifier(name.slice('project-split.'.length)))
    return typeof value==='number'&&Number.isFinite(value)&&value>0&&value<100
  if(!name.startsWith('workflow.positions.')||!identifier(name.slice('workflow.positions.'.length))||!map(value))return false
  return Object.entries(value).every(([axis,points])=>
    (axis==='wide'||axis==='tall')&&(points===undefined||map(points)&&Object.entries(points).every(([id,p])=>
      identifier(id)&&map(p)&&Object.keys(p).length===2&&Number.isFinite(p.x)&&Number.isFinite(p.y))))
}

export function useMedia(query: string) {
  const [matches, setMatches] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const media = matchMedia(query)
    const change = () => setMatches(media.matches)
    change()
    media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [query])
  return matches
}
