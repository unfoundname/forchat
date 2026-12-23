import { BookOpen, CircleAlert, FileCheck2, GitBranch, ListChecks, MessageSquare, NotebookPen, PanelsTopLeft, Radar } from 'lucide-react'

export const panelRegistry={
  needs:{name:'需求树',icon:ListChecks},
  git:{name:'Git 变更',icon:GitBranch},
  runs:{name:'运行任务',icon:Radar},
  incidents:{name:'异常记录',icon:CircleAlert},
  deliveries:{name:'交付物',icon:FileCheck2},
  chat:{name:'会话',icon:MessageSquare},
  notes:{name:'随手记',icon:NotebookPen},
  knowledge:{name:'知识与参考',icon:BookOpen},
  outline:{name:'创作大纲',icon:PanelsTopLeft},
}
export type PanelId=keyof typeof panelRegistry
export type Side=0|1
export type Arrangement={columns:[PanelId[],PanelId[]];width:number;weights:Partial<Record<PanelId,number>>}
export type Layout={name:string;id:string;value:Arrangement}
export type LayoutBook={current:Layout;custom:Layout[]}
const make=(id:string,name:string,a:PanelId[],b:PanelId[],width=44):Layout=>({
  id,name,value:{columns:[a,b],width,weights:{}},
})
export const presets=[
  make('development','开发工作台',['needs','git'],['runs','incidents'],45),
  make('review','验收工作台',['deliveries','needs'],['chat','incidents'],46),
  make('writing','写作工作台',['outline','notes'],['chat','knowledge'],46),
  make('research','研究工作台',['knowledge','deliveries'],['notes','chat'],48),
]
export const defaultLayout=(projectId:string)=>presets[projectId==='harbor'?2:projectId==='notes'?3:0]

// Saved layouts contain only registration keys, size ratios and order. Never copy
// messages, files or plugin contents into a layout snapshot.
export function normalize(value:Arrangement,fallback:Arrangement):Arrangement {
  if(!Array.isArray(value?.columns))return fallback
  const seen=new Set<PanelId>()
  const weights:Arrangement['weights']={}
  function column(list:PanelId[]) {
    if(!Array.isArray(list))return []
    return list.filter(id=>{
      if(typeof id!=='string'||!Object.hasOwn(panelRegistry,id)||seen.has(id))return false
      seen.add(id)
      const weight=value.weights?.[id]
      if(typeof weight==='number'&&Number.isFinite(weight)&&weight>0)weights[id]=Math.max(.05,Math.min(weight,20))
      return true
    })
  }
  const left=column(value.columns[0]),right=column(value.columns[1])
  if(!seen.size)return fallback
  const width=Number.isFinite(value.width)?Math.max(24,Math.min(55,value.width)):fallback.width
  return {columns:left.length?[left,right]:[right,[]],width,weights}
}
export function place(value:Arrangement,id:PanelId,side:Side,index:number):Arrangement {
  const columns:[PanelId[],PanelId[]]=[value.columns[0].filter(item=>item!==id),value.columns[1].filter(item=>item!==id)]
  const at=value.columns[side].indexOf(id)
  const before=index-(at>=0&&at<index?1:0)
  columns[side].splice(Math.max(0,before),0,id)
  return normalize({...value,columns},value)
}
export function hidePanel(value:Arrangement,id:PanelId):Arrangement {
  return normalize({...value,columns:[value.columns[0].filter(p=>p!==id),value.columns[1].filter(p=>p!==id)]},value)
}
export function weightsFor(layout:Arrangement,a:PanelId,b:PanelId,proportion:number):Arrangement {
  const total=(layout.weights[a]??1)+(layout.weights[b]??1)
  const part=Math.min(.94,Math.max(.06,proportion))
  return {...layout,weights:{...layout.weights,[a]:part*total,[b]:(1-part)*total}}
}
