import { lazy } from 'react'
import type { Monitor } from '../dispatch/model'
import type { ConversationStore } from '../session/model'
import type { Memory } from '../knowledge/model'
import type { Catalog } from '../studio/catalog'
const Knowledge=lazy(async()=>({default:(await import('../knowledge/Knowledge')).Knowledge}))
const Extensions=lazy(async()=>({default:(await import('../extensions/Extensions')).Extensions}))
const FlowStudio=lazy(async()=>({default:(await import('../studio/FlowStudio')).FlowStudio}))

export function ToolsView({ monitor, store, catalog, dots, memory, track }: {
  monitor:Monitor; track:Monitor['select']; memory:Memory; store:ConversationStore; catalog:Catalog; dots:boolean
}) {
  const {item}=monitor
  switch(monitor.tool){
    case 'workflows': return <FlowStudio key={item} catalog={catalog} monitor={monitor} dots={dots}
      store={store} track={track}/>
    case 'knowledge': return <Knowledge memory={memory} monitor={monitor} store={store}/>
    case 'plugins': return <Extensions catalog={catalog} memory={memory} monitor={monitor}/>
    default: return null
  }
}

