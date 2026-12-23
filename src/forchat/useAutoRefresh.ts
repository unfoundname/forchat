import {useEffect,useRef} from 'react'

// The owner performs the initial read and renders transport errors. Schedule
// the next check only when the current promise has settled. Inactive workspaces
// unsubscribe through React Activity, background windows through visibility.
export function watchRefresh(action:()=>void|Promise<unknown>,ms:number) {
  let disposed=false
  let timer:number|undefined
  let running=false
  function schedule() {
    window.clearTimeout(timer)
    if(!disposed&&!document.hidden&&!running)timer=window.setTimeout(check,ms)
  }
  async function check() {
    if(disposed||document.hidden||running)return
    running=true
    try {await action()}
    finally {running=false;schedule()}
  }
  function visibility() {
    window.clearTimeout(timer)
    if(!document.hidden)void check()
  }
  document.addEventListener('visibilitychange',visibility)
  schedule()
  return ()=>{
    disposed=true
    window.clearTimeout(timer)
    document.removeEventListener('visibilitychange',visibility)
  }
}

export function useAutoRefresh(action:()=>void|Promise<unknown>,ms:number,enabled=true,key='') {
  const callback=useRef(action)
  useEffect(()=>{callback.current=action})
  useEffect(()=>{
    if(enabled)return watchRefresh(()=>callback.current(),ms)
  },[ms,enabled,key])
}
