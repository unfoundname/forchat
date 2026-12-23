import { useId, useState, type ReactNode } from 'react'
import { Check, ChevronDown, Copy, Cpu, ListFilter, Maximize2, Minimize2, Pencil, Plus, Search, ToggleLeft, ToggleRight, X } from 'lucide-react'
import { copyText, menuFor, type ContextAction } from '../shared/context'
import { Glyph, glyphCatalog, type GlyphName } from '../shared/Glyph'
import { IconButton, Menu } from '../shared/ui'
import type { Definition } from './types'
import { capabilities } from './seeds'
import './fields.css'

interface Props {
  worker: Definition
  workers: Definition[]
  change: (value:Definition) => void
  limits?:ReactNode
}

const tabs = {
  prompt:'提示词', skills:'Skills', mcp:'MCP', tools:'Tools', hooks:'Hooks', delegates:'派发范围',
} as const
type Section = keyof typeof tabs
type Field = Exclude<Section,'prompt'>

function copyItem(label:string, text:string):ContextAction {
  return {label,icon:Copy,disabled:!text,action:()=>copyText(text)}
}

function copySelection(field:Field, worker:Definition, workers:Definition[]) {
  const text = worker[field].map(id=>field==='delegates'
    ? (id===worker.id ? worker.name : workers.find(w=>w.id===id)?.name) ?? id : id)
  return copyItem(field==='delegates'?'复制可派发的 Worker':'复制已启用项',text.join('\n'))
}

const descriptions:Record<string,string> = {
  需求拆解:'拆成独立交付的子需求，注明约束与验收条件。',
  任务编排:'识别先后依赖，安排可并发的工作。',
  交付检查:'逐项比对原始需求、文件与验证结果。',
  组件开发:'使用项目已有规范实现可复用组件。',
  状态管理:'维护页面状态、用户输入及异步更新。',
  接口联调:'核对请求参数、响应结构和异常处理。',
  音频处理:'管理通话音轨、静音状态与资源释放。',
  设备切换:'切换音频输入输出并检查断开后的恢复。',
  接口设计:'定义调用参数、返回结果和错误信息。',
  并发处理:'处理并行操作中的顺序和重复写入。',
  交互设计:'明确操作路径、状态切换与用户反馈。',
  响应式布局:'检查不同窗口下的排版和可操作区域。',
  代码审查:'核对修改范围、异常路径与回归风险。',
  变更分析:'从文件差异追踪受影响的调用方。',
  数据建模:'定义实体关系和数据约束。',
  查询优化:'分析查询条件与索引使用情况。',
  视觉对照:'对照目标状态检查排版和明暗主题。',
  可访问性检查:'检查键盘路径、焦点和可读性。',
  用例设计:'针对验收条件设计输入与预期结果。',
  回归测试:'验证变更前已通过的路径是否仍然正常。',
  技术写作:'整理使用步骤、边界条件与示例。',
  性能分析:'在相同条件下比较时延和资源用量。',
  资源检查:'检查加载顺序、文件大小和重复请求。',
  全文检索:'按关键词查找内容并返回命中位置。',
  文件分块:'拆分大文件并跟踪各片段的传输状态。',
  完整性校验:'比较传输前后的大小和文件摘要。',
  事件同步:'协调多端事件的接收、去重和顺序。',
  故事规划:'组织主线、支线和关键转折。',
  章节编排:'设置章节视角和节奏，安排情节衔接。',
  人物塑造:'结合人物经历补充动机和关系。',
  时间线整理:'按发生顺序核对事件和人物行动。',
  伏笔管理:'跟踪线索的埋设、推进与回收。',
  叙事写作:'沿用已有文风和视角撰写正文。',
  情节审查:'寻找矛盾、缺失铺垫和动机断层。',
  研究规划:'界定问题范围并组织资料收集。',
  原文定位:'回查资料中的章节与具体段落。',
  段落摘录:'提取相关内容并保留上下文和出处。',
  资料去重:'核对标题、作者与正文，合并相同资料。',
  主题归类:'按研究问题建立资料索引。',
  综述写作:'综合多份材料，归纳共识与分歧。',
  引文核对:'将文稿结论与原始材料逐条核对。',
  故障复现:'记录触发问题的环境和最短操作路径。',
  日志分析:'按时间查找异常及对应调用记录。',
  版本管理:'组织提交记录与分支间的修改。',
  文档对照:'逐段比较两份文稿的内容差异。',
  变更摘要:'按功能归纳本次修改和影响范围。',
  项目文件:'访问项目目录中的文件和文稿。',
  'Git 仓库':'查看分支、提交记录与工作区变更。',
  需求记录:'查询原始需求和派发关系。',
  浏览器预览:'在预览环境中操作页面并检查结果。',
  设备模拟器:'模拟设备尺寸、连接及输入环境。',
  接口调试:'向测试服务发起请求并读取响应。',
  界面规范:'查阅项目的布局、字体与组件约定。',
  测试数据库:'连接用于验证数据操作的测试环境。',
  知识库:'查询项目资料和已保存的长期记忆。',
  收藏夹:'读取已收藏的网页及来源信息。',
  工作日历:'查询日程、任务期限与可用时间。',
  素材库:'查找项目图片、参考样例和素材文件。',
  读取文件:'打开文件并读取指定内容。',
  搜索代码:'在项目中按名称或内容查找代码。',
  分派任务:'把子需求派发给范围内的 Worker。',
  汇总结果:'归并子任务的交付物和执行记录。',
  编辑文件:'修改项目文件并保存变更。',
  运行测试:'执行测试用例并收集失败信息。',
  查看截图:'读取界面快照并核对可见内容。',
  记录方案:'将选定方案写入项目记录。',
  查看差异:'按文件或提交查看增删内容。',
  执行查询:'运行数据库查询并读取结果。',
  调整窗口:'改变预览窗口的宽度和高度。',
  记录结果:'保存本次任务的检查结果。',
  查看日志:'读取任务和工具调用日志。',
  检查资源:'列出页面请求和资源加载状态。',
  检索资料:'按主题和关键词查找相关材料。',
  对比版本:'查看指定版本间的差异。',
  导出报告:'将执行和检查记录整理为报告。',
  查找引用:'定位使用当前定义或文件的位置。',
  派发前记录需求:'保存本次下发的原文及父需求。',
  交付前检查依赖:'核对子任务与依赖项是否就绪。',
  修改后检查类型:'记录类型检查结果及报错位置。',
  结束时释放设备:'清理任务占用的输入输出资源。',
  交付前核对界面规范:'将当前实现与项目规范逐项对照。',
  审查前读取差异:'把本次修改的文件和行加入审查上下文。',
  变更前检查数据结构:'确认现有表结构与本次变更兼容。',
  完成后归档截图:'将页面快照保存在本次交付记录中。',
  结束时归档测试报告:'保存通过、失败和未运行的用例。',
  交付前核对引用:'回查文稿中每条引用的来源。',
  索引更新后核对条数:'比较索引记录和源数据数量。',
  交付前检查文件摘要:'验证源文件与交付文件是否一致。',
  结束时归档事件记录:'保留事件顺序及设备状态。',
  写作前读取设定:'载入已有角色、时间线和世界观。',
  完稿后统计字数:'将正文和章节字数写入交付记录。',
  启动时记录需求快照:'保存本次执行开始时的需求版本。',
  交付前汇总测试结果:'整理本轮测试及尚未解决的问题。',
  启动时保存性能基线:'保留可供后续对照的测量数据。',
  修复前保存复现步骤:'记录环境、触发操作和异常现象。',
  归档前检查文件名:'按项目约定检查命名和重名文件。',
  完成后更新需求状态:'将执行结果同步至对应需求。',
}

function PromptFields({worker, workers, change}:Props) {
  const [picking, setPicking] = useState(false)
  const [focused, setFocused] = useState(false)
  const groups = useId()
  const models = [...new Set(['通用模型','推理模型','视觉模型','轻量模型',...workers.map(w=>w.model),worker.model])].filter(Boolean)
  const modelChoices = models.map(model=>({
    label:model,selected:worker.model===model,action:()=>change({...worker,model}),
  }))
  function chooseIcon(glyph:GlyphName) {
    change({...worker,glyph})
    setPicking(false)
  }
  function toggleEditor() {
    setFocused(!focused)
    setPicking(false)
  }
  return <div className={'wf-fields-scroll wf-instructions' + (focused?' writing':'')}
    onKeyDown={e=>{
      if (e.key === 'Escape' && (focused || picking)) {
        e.stopPropagation()
        setFocused(false)
        setPicking(false)
      }
    }}>
    {!focused && <>
      <div className="wf-identity">
        <button className="wf-current-icon" aria-label="选择图标" aria-expanded={picking} title="选择图标"
          onContextMenu={e=>menuFor(e,[
            {label:picking?'收起图标选择':'选择图标',icon:picking?X:Pencil,action:()=>setPicking(!picking)},
            copyItem('复制图标名称',glyphCatalog[worker.glyph]),
            copyItem('复制 Worker 名称',worker.name),
          ])}
          onClick={()=>setPicking(!picking)}>
          <Glyph glyph={worker.glyph}/><ChevronDown size={12}/>
        </button>
        <div className="wf-identity-copy">
          <input className="wf-name" aria-label="Worker 名称" value={worker.name} placeholder="Worker 名称"
            onChange={e=>change({...worker,name:e.target.value})}/>
          <div className="wf-meta" onContextMenu={e=>{
            if(!(e.target as Element).closest('.wf-model'))return
            menuFor(e,[
              ...modelChoices.map(({label,selected,action})=>({label,action,icon:selected?Check:Cpu,disabled:selected})),
              {...copyItem('复制模型名称',worker.model),separator:true},
            ])
          }}>
            <input list={groups} aria-label="分类" value={worker.group} placeholder="输入分类"
              onChange={e=>change({...worker,group:e.target.value})}/>
            <datalist id={groups}>{[...new Set(workers.map(w=>w.group))].filter(Boolean).map(g=><option value={g} key={g}/>)}</datalist>
            <Menu label="选择模型" className="mod-button wf-model" choices={modelChoices}>
              <Cpu size={14}/><span className="truncate">{worker.model || '选择模型'}</span><ChevronDown size={13}/>
            </Menu>
          </div>
        </div>
      </div>
      {picking && <div className="wf-icons" role="group" aria-label="节点图标">
        {(Object.keys(glyphCatalog) as GlyphName[]).map(glyph=><button key={glyph} title={glyphCatalog[glyph]}
          aria-label={glyphCatalog[glyph]} aria-pressed={worker.glyph===glyph}
          onContextMenu={e=>menuFor(e,[
            {label:'使用此图标',icon:Check,action:()=>chooseIcon(glyph)},
            copyItem('复制图标名称',glyphCatalog[glyph]),
            {label:'收起图标选择',icon:X,action:()=>setPicking(false)},
          ])}
          onClick={()=>chooseIcon(glyph)}>
          <Glyph glyph={glyph}/>
        </button>)}
      </div>}
      <label className="wf-description">
        <span onContextMenu={e=>{
          const input=e.currentTarget.closest('label')?.querySelector('textarea')
          menuFor(e,[
            {label:'编辑职责',icon:Pencil,action:()=>input?.focus()},
            copyItem('复制职责',worker.description),
          ])
        }}>职责</span>
        <textarea value={worker.description} rows={2} placeholder="描述主要职责与交付内容"
          onChange={e=>change({...worker,description:e.target.value})}/>
      </label>
    </>}
    <div className="wf-editor-head" onContextMenu={e=>menuFor(e,[
      {label:focused?'还原提示词':'展开提示词',icon:focused?Minimize2:Maximize2,action:toggleEditor},
      copyItem('复制系统提示词',worker.prompt),
    ])}>
      <span>系统提示词</span>
      <div className="spacer"/><small>{Array.from(worker.prompt).length} 字</small>
      <IconButton label={focused?'还原提示词':'展开提示词'} icon={focused?Minimize2:Maximize2} size={15}
        onClick={toggleEditor}/>
    </div>
    <textarea aria-label="系统提示词" className="wf-prompt-text" rows={9} value={worker.prompt}
      placeholder="写下工作步骤、约束和验收条件" onChange={e=>change({...worker,prompt:e.target.value})}/>
  </div>
}

type Option = { id:string; label:string; detail:string; glyph?:GlyphName; group?:string }

function Choices({worker, workers, change, field, limits}:Props & {field:Field}) {
  const [query,setQuery] = useState('')
  const [enabledOnly,filter] = useState(false)
  const selected = worker[field]
  const name = tabs[field]
  const keyword = query.trim().toLowerCase()
  // Stable order while toggling: the next switch stays under the pointer.
  const [initial] = useState(()=>new Set(selected))
  const options:Option[] = field === 'delegates'
    ? [{id:worker.id,label:'允许同模板自派发',detail:'每个子实例负责独立需求，还需在工作流中设置深度并启用连线。',glyph:worker.glyph,group:worker.name},
        ...workers.filter(w=>w.id!==worker.id).map(w=>({id:w.id,label:w.name,detail:w.description,glyph:w.glyph,group:w.group}))]
    : [...new Set([...capabilities[field],...workers.flatMap(w=>w[field]),...initial,...selected])].map(id=>({
      id,label:id,detail:Object.hasOwn(descriptions,id)?descriptions[id]:'自定义 ' + name,
    }))
  const shown = options.filter(option=>(!enabledOnly || selected.includes(option.id))
    && [option.label,option.group,option.detail].some(text=>text?.toLowerCase().includes(keyword)))
    .sort((a,b)=>field==='delegates' && (a.id===worker.id||b.id===worker.id)
      ? Number(b.id===worker.id)-Number(a.id===worker.id)
      : Number(initial.has(b.id))-Number(initial.has(a.id)))
  const canAdd = field !== 'delegates' && keyword && !options.some(item=>item.label.toLowerCase()===keyword)
  function toggle(id:string) {
    const list = selected.includes(id) ? selected.filter(value=>value!==id) : [...selected,id]
    change({...worker,[field]:list})
  }
  const filterAction:ContextAction = {
    label:enabledOnly?'显示全部':'仅显示已启用项',icon:ListFilter,action:()=>filter(!enabledOnly),
  }
  function itemActions(item:Option):ContextAction[] {
    const enabled = selected.includes(item.id)
    const self = field==='delegates' && item.id===worker.id
    const label = self ? (enabled?'停用同模板自派发':'允许同模板自派发')
      : field==='delegates' ? (enabled?'取消派发权限':'允许派发')
      : enabled?'停用':'启用'
    return [
      {label,icon:enabled?ToggleLeft:ToggleRight,action:()=>toggle(item.id)},
      filterAction,
      {...copyItem('复制名称',self?worker.name:item.label),separator:true},
      copyItem('复制说明',item.detail),
    ]
  }
  function add() {
    if (!canAdd) return
    const value = query.trim()
    toggle(value)
    setQuery(value)
    filter(false)
  }
  return <>
    <div className="wf-lookup">
      <label className="mod-search">
        <Search size={16}/>
        <input value={query} placeholder={field==='delegates'?'搜索 Worker 或分类':'搜索或添加 '+name}
          aria-label={'搜索'+(field==='delegates'?'':' ')+name} onChange={e=>setQuery(e.target.value)}
          onKeyDown={e=>{
            if(e.key==='Enter' && !e.nativeEvent.isComposing && canAdd) { e.preventDefault(); add() }
            if(e.key==='Escape' && query) { e.stopPropagation(); setQuery('') }
          }}/>
      </label>
      {query && <IconButton icon={X} label="清除筛选" size={14} onClick={()=>setQuery('')}
        onContextMenu={e=>menuFor(e,[{label:'清除筛选',icon:X,action:()=>setQuery('')},filterAction])}/>}
      <button className="mod-button" title="仅显示已启用项" aria-label="仅显示已启用项"
        onContextMenu={e=>menuFor(e,[filterAction,copySelection(field,worker,workers)])}
        aria-pressed={enabledOnly} onClick={()=>filter(!enabledOnly)}>
        <ListFilter size={14}/>已启用 {selected.length}
      </button>
    </div>
    <div className="wf-fields-scroll wf-options" key={keyword + enabledOnly}>
      {shown.map(item=><div key={item.id}><button type="button" role="switch" aria-label={item.label}
        onContextMenu={e=>menuFor(e,itemActions(item))}
        aria-checked={selected.includes(item.id)} className="wf-cap" onClick={()=>toggle(item.id)}>
        {item.glyph && <Glyph glyph={item.glyph}/>}
        <span className="wf-cap-text"><b>{item.label}</b><small>{item.detail}</small></span>
        <span className="wf-knob" aria-hidden="true"/>
      </button>
        {field==='delegates' && item.id===worker.id && selected.includes(worker.id) && limits}
      </div>)}
      {canAdd && <button className="wf-add-cap" onClick={add}
        onContextMenu={e=>menuFor(e,[
          {label:'添加并启用',icon:Plus,action:add},copyItem('复制名称',query.trim()),
        ])}>
        <Plus size={16}/><span className="truncate">添加「{query.trim()}」</span>
      </button>}
      {!shown.length && !canAdd && <div className="mod-empty">{enabledOnly ? '没有符合条件的已启用项' : '没有找到匹配项'}</div>}
    </div>
  </>
}

export function WorkerFields(props:Props) {
  const [section,setSection] = useState<Section>('prompt')
  return <div className="wf-fields">
    <div className="wf-sections" role="group" aria-label="Worker 配置">
      {(Object.keys(tabs) as Section[]).map(key=><button key={key} aria-label={tabs[key]}
        onContextMenu={e=>menuFor(e,[
          {label:'打开'+tabs[key],icon:Pencil,action:()=>setSection(key),disabled:key===section},
          key==='prompt'? copyItem('复制系统提示词',props.worker.prompt) : copySelection(key,props.worker,props.workers),
          copyItem('复制 Worker 配置',JSON.stringify(props.worker,null,2)),
        ])}
        aria-pressed={key===section} onClick={()=>setSection(key)}>
        {key==='delegates'?<>派发<span>范围</span></>:tabs[key]}
        {key!=='prompt' && <small>{props.worker[key].length}</small>}
      </button>)}
    </div>
    {section==='prompt'?<PromptFields {...props} key={props.worker.id}/> :
      <Choices {...props} field={section} key={props.worker.id + section}/>}
  </div>
}

