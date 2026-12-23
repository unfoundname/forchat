import { useEffect, useRef, useState } from 'react'

// Each update starts from the latest saved collection. An idle window must never
// write its initial React state back over another window's folders or messages.
export function useRecords<T>(name:string, initial:T) {
  const key='workbench.v1.'+name
  const cache=useRef<{key:string;raw:string;value:T}|undefined>(undefined)
  function read():T {
    const raw=localStorage.getItem(key)
    if(raw===null)return initial
    // Always read the latest string, but retain immutable object identities
    // when no other window has changed the collection since the last read.
    if(cache.current?.key===key&&cache.current.raw===raw)return cache.current.value
    const data=JSON.parse(raw)
    if(!data || typeof data!=='object' || Array.isArray(data)!==Array.isArray(initial)) {
      throw new Error('本机记录格式不正确。')
    }
    cache.current={key,raw,value:data}
    return data
  }
  const [value,update]=useState<T>(()=>{
    try { return read() } catch { return initial }
  })
  useEffect(()=>{
    const sync=(event:StorageEvent)=>{
      if(event.key!==key || event.newValue===null)return
      try { update(read()) } catch { /* Preserve the last readable copy. */ }
    }
    window.addEventListener('storage',sync)
    // Another sample window may have opened a project between initial render
    // and this subscription, particularly while the app bundle was loading.
    try {if(localStorage.getItem(key)!==null)update(read())} catch { /* Keep the last good view. */ }
    return ()=>window.removeEventListener('storage',sync)
  },[key])
  function save(merge:(latest:T)=>T) {
    const next=merge(read())
    const raw=JSON.stringify(next)
    localStorage.setItem(key,raw)
    cache.current={key,raw,value:next}
    update(next)
  }
  return [value,save] as const
}

