import { useEffect, useMemo } from 'react'
import { usePreference } from '../shared/preferences'
import { initialFlows, initialWorkers } from './seeds'
import type { Workflow, Definition } from './types'
import { changeFlow, changeWorker, withVersions, type CatalogData } from './versions'

// Existing catalogs retain user definitions and historical snapshots. Grant the
// shared lead its two new targets only when installing the new built-in once.
export function upgradeCatalog(data:CatalogData,at:string) {
  const template=initialFlows.find(f=>f.id==='requirement-driven')!
  if (data.flows.some(f=>f.id===template.id)) return withVersions(data,at)
  const additions=initialWorkers.filter(w=>template.members.includes(w.id)&&!data.workers.some(existing=>existing.id===w.id))
  const workers=[...data.workers,...additions]
  const lead=workers.find(w=>w.id===template.root)!
  const delegates=[...new Set([...lead.delegates,...template.members.filter(id=>id!==template.root)])]
  const updated=changeWorker({...data,workers},{...lead,delegates},at)
  return changeFlow(updated,template,at,'添加内置需求驱动流程')
}

export function useCatalog() {
  const [data, write] = usePreference<CatalogData>('studio', { flows:initialFlows, workers:initialWorkers })
  const catalog = useMemo(() => upgradeCatalog(data,new Date().toISOString()), [data])
  useEffect(() => {
    if (data.versions !== catalog.versions) write(old => old === data ? catalog : old)
  }, [data,catalog,write])

  function saveFlow(flow:Workflow, note?:string) {
    const at = new Date().toISOString()
    write(old => changeFlow(old,flow,at,note))
  }
  function saveWorker(worker:Definition) {
    const at = new Date().toISOString()
    write(old => changeWorker(old,worker,at))
  }
  return { ...catalog, saveFlow, saveWorker }
}
export type Catalog = ReturnType<typeof useCatalog>

