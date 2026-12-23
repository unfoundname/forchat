import {usePreference} from '../shared/preferences'
import {initialEntries,type Entry} from './entries'

export function today() {
  const date=new Date()
  return [date.getFullYear(),date.getMonth()+1,date.getDate()].map(n=>String(n).padStart(2,'0')).join('-')
}

export function useKnowledge() {
  const [entries,setEntries]=usePreference<Entry[]>('knowledge',initialEntries)
  function save(item:Entry) {
    setEntries(old=>[item,...old.filter(e=>e.id!==item.id)])
  }
  return {entries,save}
}
export type Memory = ReturnType<typeof useKnowledge>

