import type { Definition, Workflow } from '../studio/types'
import type { Run } from '../data/runs'
import { inspectFlow } from '../studio/flowRules'

type Request = {
  id: string
  sessionId: string
  project: string
  requestId: string
  body: string
  filenames: string[]
  flows: Workflow[]
  workers: Definition[]
  now: number
  parentRun?: Run
}

type Instance = Run['workers'][number]

const splitRequest = /(?:按(?:照)?(?:子?需求|功能)(?:来)?(?:拆分|分解|拆解|分派|派发)|需求驱动(?:开发)?|requirement-driven)/i
const leadingCue = new RegExp('^(?:请|麻烦|帮我|用|使用|通过|采用|启动|运行|工作流|「|“|\\s)*' + splitRequest.source + '[」”]?(?:工作流|流程)?[：:，,\\s]*', 'i')
const listMarker = /^(?:[-*+•]\s*|[（(][一二三四五六七八九十\d]+[）)]\s*|[一二三四五六七八九十]+、\s*|(\d+(?:\.\d+)*)(?:[、.)）]|\s+)\s*)/

type Item = { text: string; children: Map<string, Item> }

// 列表缩进与分级编号表示从属关系。只在同一级合并重复项，保留不同功能里的同名需求。
function parseItems(body: string): Item[] {
  const roots = new Map<string, Item>()
  const stack: { indent: number; item: Item }[] = []
  function insert(rows: Map<string, Item>, text: string) {
    const item = rows.get(text) ?? { text, children: new Map<string, Item>() }
    rows.set(text, item)
    return item
  }
  const lines = body
    .replace(leadingCue, '')
    .replace(/(\S)[ \t]+(?=\d+[、.)）](?!\d))/g, '$1\n')
    .split(/\n|[；;][ \t]*/)
  // A heading followed by a numbered list identifies the task, not an extra sibling.
  if(lines.length>1 && !listMarker.test(lines[0].trim()) && listMarker.test(lines[1].trim()) &&
    !/^\s/.test(lines[1]) && (leadingCue.test(body) || /[：:]$/.test(lines[0].trim()))) lines.shift()
  for (const raw of lines) {
    const line = raw.trim()
    const marker = line.match(listMarker)
    const text = line.slice(marker?.[0].length ?? 0).replace(/[。；：:，,]+$/, '').trim()
    if (!text || splitRequest.test(text) && /[：:]$/.test(line)) continue
    const numbered = marker?.[1]?.split('.').length ?? 1
    const indent = Math.max(numbered - 1, raw.match(/^\s*/)![0].replace(/\t/g, '  ').length)
    while (stack.length && stack.at(-1)!.indent >= indent) stack.pop()
    const rows = stack.at(-1)?.item.children ?? roots
    const group = text.match(/^([^：:]{1,24}?)(?:[：:]|[，,]?(?:包括|包含))\s*(.+)$/)
    const parts = (group?.[2] ?? text).split(/、|[，,](?:并且|同时|另外)?|以及/).map(s => s.trim()).filter(Boolean)
    if (group && parts.length > 1) {
      const item = insert(rows, group[1])
      for (const part of parts) insert(item.children, part)
      stack.push({ indent, item })
    } else if (parts.length > 1) {
      for (const part of parts) insert(rows, part)
    } else {
      stack.push({ indent, item: insert(rows, text) })
    }
  }
  return [...roots.values()]
}

const routes: [RegExp, string][] = [
  [/故障|报错|异常|修复|修一下|闪退|崩溃|bug|不生效|无法|失效|回跳/i, 'fix'],
  [/小传|人物档案|角色设定|人物关系|人物设定|角色背景/, 'character'],
  [/小说|章节|第.+[章卷]|大纲|情节|伏笔|故事|续写|主角|世界观/, 'novel'],
  [/文献|论文|综述|参考资料|摘录|资料整理|整理.{0,8}资料|知识库|引文|书目/, 'literature'],
  [/附件|文件传输|断点|续传|上传|下载|大文件|分块/, 'files'],
  [/搜索|检索|全文索引|查找消息/, 'search'],
  [/免打扰|静音时段|通知|推送|消息提醒|提示音|未读/, 'messages'],
  [/前后端|全栈|搭建|完整实现|从零|新建项目/, 'fullstack'],
  [/css|样式|排版|颜色|图标|按钮|圆角|间距|边距|行高|字号|布局|窄屏|响应式|移动端|前端|页面|放大|缩小|大一点|小一点/i, 'optimize'],
  [/群聊|成员|语音|通话|聊天|登录|后端|接口/, 'fullstack'],
]

function chooseFlow(input: Request) {
  const { flows, workers, body, filenames, parentRun, project } = input
  const named = flows.filter(flow => body.includes(flow.name) && flow.name)
    .sort((a, b) => b.name.length - a.name.length)[0]
  const route = (text: string) => routes.find(([pattern]) => pattern.test(text))?.[1]
  const byProject: Record<string, string> = { 雾港来信: 'novel', 个人站点: 'optimize', 研究笔记: 'literature' }
  const multi = body.split(/[\n；;]/).filter(line => listMarker.test(line.trim())).length > 1 ||
    /[；;].+[；;]|(?:实现|支持|新增|需要|完成)[^。\n]+、[^。\n]+、/.test(body)
  const requested = splitRequest.test(body) || (multi && !named) ? 'requirement-driven' : named?.id
  const ids = [requested, route(body), route(filenames.join(' ')), parentRun?.workflowId, byProject[project],
    filenames.some(path => /\.(pdf|bib|ris)$/i.test(path)) ? 'literature' : undefined, 'fullstack']
  const candidates = new Set([...ids.map(id => flows.find(flow => flow.id === id)), ...flows])
  for (const flow of candidates) {
    if (flow && !inspectFlow(flow, workers).issues.length) return flow
  }
  throw new Error('没有可运行的工作流。请先检查主控、派发权限和节点连接。')
}

// 这些是本地预演的分工和验收口径。实际可派发对象始终由当前工作流决定。
const jobs: Record<string, [task: string, check: string]> = {
  frontend: ['梳理界面状态', '操作入口清楚，取消或失败后用户输入仍在'],
  backend: ['核对接口约定', '返回值覆盖成功与失败，重复请求不会产生两份记录'],
  audio: ['检查音频切换', '切换设备保留静音状态，结束通话后释放音轨'],
  design: ['推敲操作路径', '窄窗口下仍能找到主要操作，返回后保留当前位置'],
  database: ['核对数据一致性', '并发更新后记录唯一，旧状态不会覆盖新状态'],
  review: ['审查变更边界', '指出可能受影响的调用方，并给出复现步骤'],
  visual: ['对照界面细节', '深浅色下文字可读，长内容不会遮挡操作入口'],
  qa: ['整理回归用例', '列明初始条件、操作步骤和可观察的预期结果'],
  performance: ['拟定性能对照', '前后使用相同的设备、数据量和缓存条件'],
  transfer: ['核对传输断点', '回执按分块去重，重连时仅补发缺失部分'],
  signal: ['整理事件顺序', '多端同时在线或重连时，同一消息只触发一次有效提醒'],
  search: ['设计检索样本', '核对同名、跨日、撤回和跨页场景的结果'],
  plot: ['编排章节转折', '每段都有推动下一场景的选择或新信息'],
  character: ['梳理人物动机', '每个选择都符合人物当时掌握的信息'],
  clues: ['安排伏笔回收', '区分初次出现、误读与揭晓，保留指定悬念'],
  writer: ['组织叙述段落', '沿用前文视角和称谓，交代人物行动与后果'],
  logic: ['复核叙事逻辑', '对照时间、位置与角色证词，标出需要解释的冲突'],
  sources: ['归并同源资料', '同一原文只收录一次，不同版本保留差异'],
  extract: ['整理原文线索', '区分原文、转述和推断，缺失的出处明确标为待核对'],
  summary: ['编排主题综述', '每个主题都有问题、依据和适用范围'],
  citation: ['核对引用范围', '引用能回到具体段落，未提供的来源不编入索引'],
  docs: ['汇编交付清单', '列出用户入口、操作方式和仍需实测的项目'],
}

function outline(flow: Workflow, body: string): [string, string] {
  switch (flow.id) {
    case 'character': return ['人物小传提纲', '先按时间列出改变人物处境的三次选择。每次交代他看到了什么、隐瞒了什么，以及谁因此改变了对他的判断。']
    case 'novel': return ['章节编排建议', '开场让视角人物发现一处与旧线索不符的细节。中段让人物据此作出一次可以理解的误判。收尾用另一人的证词校正时间线，给下一章留下尚未解释的动机。']
    case 'literature': return ['资料整理提纲', '按研究问题分组，把同一原文的不同转载合并。每组分别列出原作者的结论、适用条件和反例。保留尚缺原文的条目，待核对后再计入正式引用。']
    case 'files': return ['传输与恢复方案', '按接收端已确认的字节计算进度。断网后核对源文件和已有分块，恢复时只补发缺块。用户主动暂停的任务继续保持暂停，合并并核对摘要后再开放下载。']
    case 'search': return ['检索场景清单', '先在单个会话中检索，再叠加日期和发言人。检查撤回消息是否清除、翻页时是否重复。打开原文再返回时，应恢复之前的筛选条件和阅读位置。']
    case 'messages': return ['多端消息规则', '先核对当前会话和设备的阅读状态，再应用个人提醒偏好。重复事件只处理一次，旧设备重连时沿用较新的阅读位置，避免已读消息再次提醒。']
    case 'fix': return ['复现与回归步骤', '从操作前的初始状态开始，分别记录用户动作、服务返回和界面变化。找出首次偏离预期的环节。修正后沿原路径复测，再检查重复操作与中途退出是否引入新问题。']
    case 'optimize': return ['界面调整说明', '在原有组件内调整目标元素，保留相邻内容的对齐与操作顺序。对照常规宽度、窄窗口和长文案，检查换行后操作入口是否仍完整可见。']
    case 'fullstack':
      if (/备注名|联系人备注/.test(body)) return ['联系人备注方案', '在联系人详情中编辑备注。保存后列表和详情同步显示新名称，原昵称保留在资料中。搜索时同时匹配备注和昵称，清空备注后恢复原昵称。']
      if (/语音|通话|麦克风|耳机/.test(body)) return ['通话交互方案', '从会话发起呼叫，接通后显示计时、静音和挂断操作。切换会话时保留返回通话的入口。双方同时挂断也只记录一次通话，计时从实际接通时开始。']
      if (/成员|群聊|群主|入群/.test(body)) return ['群聊管理方案', '按群主、管理员和普通成员区分入口。操作前核对当前角色，审批结果同步到名册和待办。两人同时处理同一申请时，只接受首个有效决定。']
  }
  return ['功能交付说明', flow.description || '从用户入口到最终结果逐步核对，保留正常操作、异常处理和再次进入时的预期表现。']
}

function plan(input: Request, flow: Workflow, title: string, context: string) {
  const definition = new Map(input.workers.map(worker => [worker.id, worker]))
  const children = new Map<string, string[]>()
  const depthLimit = flow.maxDepth ?? flow.members.length
  const limit = flow.maxWorkers ?? Math.max(128, flow.members.length)
  const driven = flow.id === 'requirement-driven'
  const compact = flow.id === 'optimize' && input.body.length <= 55 &&
    /样式|按钮|图标|间距|边距|圆角|颜色|字号|大一点|小一点|css/i.test(input.body)
  for (const [from, to] of flow.edges) {
    if (compact && !['frontend', 'visual'].includes(to)) continue
    if (to === 'audio' && !/音频|语音|通话|静音|耳机|麦克风|声音|提示音/.test(input.body)) continue
    if (!children.has(from)) children.set(from, [])
    children.get(from)!.push(to)
  }
  const instances: Instance[] = []
  const queue: { worker: Instance; depth: number; item?: Item }[] = []
  function assign(role: string, depth: number, parent?: Instance, item?: Item) {
    const worker = definition.get(role)!
    const id = input.id + '-w' + (instances.length + 1)
    const [task, check] = jobs[role] ?? [worker.name, worker.description || '列明可核对的结果和验收方式']
    const shared = parent && flow.edges.filter(([,to])=>to===role).length>1
    const instance: Instance = {
      id, parent: parent?.id, definitionId: role, requirementId: parent ? 'req-' + id : input.requestId,
      name: worker.name, glyph: worker.glyph, task: shared ? task+' · '+parent.name : parent ? task : title,
      checks: parent ? [check] : ['每项要求都有可追溯的分工', '明确区分模拟说明和实际操作结果'],
      instruction: parent
      ? `围绕「${title}」，接续${parent.name}的「${parent.task}」。${worker.description}\n核对要点：${check}。`
      : `在「${input.project}」中按「${flow.name}」分派以下需求。\n${context}\n按职责整理处理建议和验收条件，汇总为可对照的交付说明。`,
      action: parent ? '等待上级派发' : '拆解需求与核对分工', state: parent ? 'waiting' : 'running',
    }
    if (item && parent) {
      instance.task = item.text
      instance.checks = [`从「${parent.task}」入口验证「${item.text}」`, '检查重复操作和返回后的状态']
      instance.instruction = `负责「${parent.task}」中的「${item.text}」。` +
        (item.children.size ? '与下级约定输入输出，汇总后核对整条操作路径。' : '独立交付这个结果，记录验收步骤和预期表现。')
    }
    if (role === 'reviewer' && parent) {
      instance.auxiliary = true
      instance.task = '独立验收'
      instance.action = '等待整合与主需求检查'
      instance.instruction = '从整合后的入口独立复核下列主需求，逐项记录预期与实际差异，不参与实现。\n' + context
      instance.checks = ['逐项对照原始操作与预期结果', '复查子项之间的衔接与异常路径']
    }
    instances.push(instance)
    queue.push({ worker: instance, depth, item })
  }
  assign(flow.root, 0)
  // 一个短小、独立的请求可以由执行者直接交付，复杂或显式指定工作流的请求仍按编排展开。
  const single = input.body.trim().length <= 16 && !input.filenames.length
    && !input.body.includes(flow.name) && !/(完整|多端|多人|跨端|重构|全栈|语音通话|群聊|并行|[，,、；;]|并且|同时)/.test(input.body)
  const recursive = flow.edges.some(([a,b]) => a === b)
  if (single && !driven && !recursive) {
    instances[0].checks = ['逐项核对原需求及变更范围','给出可验证的操作步骤']
    instances[0].action = '整理需求和验收条件'
    return instances
  }
  // 广度优先派发，让同级需求优先获得独立实例。达到限制时上级接手余项。
  const roots = driven || recursive ? parseItems(input.body) : []
  if (!roots.length) roots.push({ text: title, children: new Map() })
  const review = depthLimit > 0 && limit >= 3 && children.get(flow.root)?.includes('reviewer')
  const budget = limit - (review ? 1 : 0)
  for (const { worker: parent, depth, item } of queue) {
    const role = parent.definitionId!
    const targets = children.get(role) ?? []
    const split = depth === 0 && driven ? 'work' : role
    if ((depth === 0 && driven) || targets.includes(role) || item) {
      const parts = item ? [...item.children.values()] : roots
      const deferred: Item[] = []
      for (const part of parts) {
        if (depth < depthLimit && instances.length < budget && targets.includes(split)) {
          assign(split, depth + 1, parent, part)
        } else deferred.push(part)
      }
      if (deferred.length) {
        for (const part of deferred) deferred.push(...part.children.values())
        const text = deferred.map(part => part.text).join('、')
        parent.instruction += '\n由本层一并交付：' + text
        parent.checks!.push('本层同时验收' + text)
      }
    }
    if (depth >= depthLimit || driven || parent.auxiliary) continue
    for (const child of targets) {
      if (instances.length >= budget) break
      if (child === role || child === 'reviewer' && depth === 0) continue
      assign(child, depth + 1, parent)
    }
  }
  if (review) assign('reviewer', 1, instances[0])
  return instances
}

export function dispatch(input: Request): Run {
  const { id, requestId, sessionId, project, body, filenames, parentRun, now } = input
  const flow = chooseFlow(input)
  const first=body.split('\n')[0].trim().replace(leadingCue,'').replace(/[：:]$/,'').trim()
  const heading=body.includes('\n')&&!listMarker.test(first) && first
  const brief = heading || body.replace(/\s+/g, ' ').trim().replace(/[。！？]+$/g, '') || filenames.join('、') || flow.name
  const title = brief.length > 22 ? brief.slice(0, 21) + '…' : brief
  const context = [
    body.trim(),
    parentRun && `关联上次交付「${parentRun.title}」，保留本次未要求变更的部分。`,
    filenames.length && `随附材料：${filenames.join('、')}。本地预演仅记录文件名，内容需另行核对。`,
  ].filter(Boolean).join('\n')
  const workers = plan(input, flow, title, context)
  const driven = flow.id === 'requirement-driven'
  const [artifact, detail] = driven
    ? ['需求分工', workers.filter(w => w.definitionId === 'work').map(w => w.instruction).join('\n') || workers[0].instruction]
    : outline(flow, body)
  const checks = [...new Set((driven ? workers : workers.slice(1)).flatMap(worker => worker.checks ?? []))]
  const verification = checks.length ? checks.map((check,i) => (i+1)+'. '+check+'。').join('\n') : '对照原始要求逐项确认处理建议，记录仍需调整的部分。'
  return {
    id, requestId, sessionId, project, title, revisionOf: parentRun?.id, submittedAt: now,
    workflow: flow.name, workflowId: flow.id, status: 'running', elapsed: 0, workers,
    sample: {
      request: body,
      reply: `「${flow.name}」预演已结束。我整理了${artifact}和验收要点。${filenames.length ? '附件仅记录文件名，内容还需核对。' : ''}`,
      artifactTitle: title.length>14 ? artifact : title + ' · ' + artifact,
      paragraphs: [
        { title: '本次需求', text: context },
        { title: artifact, text: detail },
        { title: '验收要点', text: verification },
        { title: '预演范围', text: '这份说明来自本地工作流预演。未操作外部服务、读写项目文件或执行真实测试。' },
      ],
    },
  }
}

export function durationSeconds(run: Run) {
  return 27 + Math.min(run.workers.length, 14)
}

// 直接从提交时间还原进度。后台标签页暂停计时、重新打开页面时都无需补跑定时器。
export function progress(run: Run, now: number): Run {
  if (run.submittedAt == null || run.status !== 'running') return run
  const duration = durationSeconds(run)
  const elapsed = Math.min(duration, Math.floor((now - run.submittedAt) / 1000))
  if (elapsed <= run.elapsed) return run
  const depth = new Map<string, number>()
  let levels = 0
  for (const worker of run.workers) {
    const level = worker.parent ? (depth.get(worker.parent) ?? 0) + 1 : 0
    depth.set(worker.id, level)
    levels = Math.max(levels, level)
  }
  const done = elapsed === duration
  const review = run.workers.some(worker => worker.auxiliary)
  const implementing = review ? duration - 6 : duration
  const managers = new Set(run.workers.map(worker => worker.parent))
  const workers = run.workers.map((worker, i): Instance => {
    if (!worker.parent) {
      const action = done ? '交付说明已整理，等待人工验收'
        : review && elapsed >= implementing ? '等待独立验收结果'
        : review && elapsed >= implementing - 2 ? '整合子需求并核对主需求'
        : elapsed >= duration - 4 ? '汇总机器检查与验收条件'
        : run.workers.length === 1 ? '整理需求和验收条件'
        : elapsed >= 4 ? '协调分工与核对交付范围' : '拆解需求与核对分工'
      return { ...worker, state: done ? 'done' : 'running', action }
    }
    if (worker.auxiliary) {
      if (elapsed < implementing) return worker
      return { ...worker, state: done ? 'done' : 'running',
        action: done ? '独立验收记录已汇总' : '从交付入口复核主需求' }
    }
    const level = depth.get(worker.id)!
    const start = 1 + Math.floor(0.31 * implementing * (level - 1) / Math.max(1, levels - 1))
    // 叶子节点错峰交付，上级汇总不能早于其中任何一个子任务。
    const finish = Math.floor(implementing * (0.89 - 0.38 * level / levels)) - (managers.has(worker.id) ? 0 : i % 3)
    if (elapsed < start) return worker
    if (elapsed >= finish) return { ...worker, state: 'done', action: `已记录「${worker.task}」的验收要点` }
    return { ...worker, state: 'running', action: elapsed >= finish - 3 ? `复核「${worker.task}」的交付范围` : worker.task }
  })
  return done
    ? { ...run, workers, elapsed, status: 'review', deliveredAt: run.submittedAt + duration * 1000 }
    : { ...run, workers, elapsed }
}
