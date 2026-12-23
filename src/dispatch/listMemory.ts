import {useLayoutEffect, useRef, useState} from 'react'

type Offset={key?:string;offset:number;top:number}
const positions=new Map<string,Offset>()
const values=new Map<string,unknown>()
function store<T>(map:Map<string,T>,key:string,value:T) {
  map.delete(key)
  map.set(key,value)
  if(map.size>150)map.delete(map.keys().next().value!)
}

// A visit to another page should not discard the list the user was reading.
// Search terms and positions stay in the window and are never exported as routes.
export function useListSetting<T>(key:string,initial:T) {
  const [value,change]=useState<T>(()=>values.has(key)?values.get(key) as T:initial)
  useLayoutEffect(()=>{store(values,key,value)},[value,key])
  return [value,change] as const
}

export function useReadingPosition(key:string,order:string,selected?:string) {
  const list=useRef<HTMLDivElement>(null)
  const last=useRef<{key:string;selected?:string}|undefined>(undefined)
  useLayoutEffect(()=>{
    const box=list.current
    if(!box)return
    const area=box.getBoundingClientRect()
    const all=[...box.querySelectorAll<HTMLElement>('[data-reading-key]')]
    const before=positions.get(key)
    const explicit=last.current?.key===key&&selected&&last.current.selected!==selected
    const target=all.find(el=>el.dataset.readingKey===selected)
    if((explicit||!before)&&target) {
      const rect=target.getBoundingClientRect()
      if(rect.top<area.top)box.scrollTop+=rect.top-area.top
      else if(rect.bottom>area.bottom)box.scrollTop+=rect.bottom-area.bottom
    } else if(before) {
      const anchor=before.key&&all.find(el=>el.dataset.readingKey===before.key)
      if(before.top>0&&anchor)box.scrollTop+=anchor.getBoundingClientRect().top-area.top-before.offset
      else box.scrollTop=before.top
    } else box.scrollTop=0
    last.current={key,selected}
    function remember() {
      if(!box?.isConnected||!box.clientHeight)return
      const top=box.getBoundingClientRect().top
      let lo=0,hi=all.length
      while(lo<hi) {
        const mid=(lo+hi)>>1
        if(all[mid].getBoundingClientRect().bottom<=top+1)lo=mid+1
        else hi=mid
      }
      const item=all[lo]
      store(positions,key,{key:item?.dataset.readingKey,offset:item?item.getBoundingClientRect().top-top:0,top:box.scrollTop})
    }
    remember()
    box.addEventListener('scroll',remember,{passive:true})
    return ()=>{box.removeEventListener('scroll',remember)}
  },[key,order,selected])
  return list
}
