import type { Definition, Workflow } from './types'

export const initialWorkers: Definition[] = [
  {
    id: 'lead', name: '项目主控', glyph: 'control', group: '统筹协调', model: '推理模型',
    description: '拆分用户需求，协调各模块开发，汇总测试结果与交付物。',
    prompt: '从会话中提取用户要完成的事，保留原始表述和限制条件。按可独立交付的功能拆分需求，为每项指定负责人、依赖和验收条件。\n\n先对齐跨模块接口，再并行派发。检查子任务交付物与测试记录，发现缺口时退回原负责人。最后按需求列出完成情况、变更文件和仍需关注的问题。',
    skills: ['需求拆解', '任务编排', '交付检查'], mcp: ['项目文件', 'Git 仓库', '需求记录'],
    tools: ['读取文件', '搜索代码', '分派任务', '汇总结果'], hooks: ['派发前记录需求', '交付前检查依赖'],
    delegates: ['frontend', 'audio', 'backend', 'design', 'review', 'qa', 'performance', 'search', 'transfer', 'signal', 'docs', 'work', 'reviewer'],
  },
  {
    id: 'frontend', name: '前端开发', glyph: 'browser', group: '工程开发', model: '通用模型',
    description: '实现页面结构、组件交互与数据状态，衔接后端接口。',
    prompt: '先阅读现有组件和主题变量，再按需求补充最小的交互单元。沿用项目字体、图标与间距规则。覆盖加载、空结果、失败和恢复状态，让用户输入在重试后依然可用。交付时说明可直接试用的操作路径。',
    skills: ['组件开发', '状态管理', '接口联调'], mcp: ['项目文件', '浏览器预览'],
    tools: ['读取文件', '编辑文件', '运行测试', '分派任务'], hooks: ['修改后检查类型'],
    delegates: ['design', 'review', 'performance', 'visual', 'qa'],
  },
  {
    id: 'audio', name: '音频处理', glyph: 'audio', group: '工程开发', model: '通用模型',
    description: '管理通话音轨、输入设备与提示音的生命周期。',
    prompt: '根据场景区分通话音轨与消息提示音。切换输入设备时保留原有静音状态，新设备接管成功后再释放旧音轨。检查设备拔出、重复来电和结束通话后的资源回收，记录可复现的异常步骤。',
    skills: ['音频处理', '设备切换'], mcp: ['项目文件', '设备模拟器'],
    tools: ['读取文件', '编辑文件', '运行测试', '分派任务'], hooks: ['结束时释放设备'],
    delegates: ['review', 'qa'],
  },
  {
    id: 'backend', name: '后端开发', glyph: 'server', group: '工程开发', model: '通用模型',
    description: '实现服务接口、业务校验与多端状态同步。',
    prompt: '从调用方需要的输入输出出发，约定返回结果与失败原因。把业务校验放在写入前，检查重试与并发操作对同一份数据的影响。为关键路径补充接口用例，把涉及持久化的规则交给数据服务核对。',
    skills: ['接口设计', '并发处理', '接口联调'], mcp: ['项目文件', '接口调试'],
    tools: ['读取文件', '编辑文件', '运行测试', '分派任务'], hooks: ['修改后检查类型'],
    delegates: ['database', 'signal', 'review', 'qa', 'docs'],
  },
  {
    id: 'design', name: '交互设计', glyph: 'design', group: '产品设计', model: '视觉模型',
    description: '梳理用户操作路径，明确布局、反馈和边界状态。',
    prompt: '沿用户完成任务的顺序整理页面状态。对照已有界面，优先复用现有操作和排版。说明窄窗口、长文案、空数据与键盘操作下的变化，为视觉审查提供可复现的预览条件。',
    skills: ['交互设计', '响应式布局'], mcp: ['界面规范', '浏览器预览'],
    tools: ['读取文件', '查看截图', '记录方案', '分派任务'], hooks: ['交付前核对界面规范'],
    delegates: ['visual', 'docs'],
  },
  {
    id: 'review', name: '代码审查', glyph: 'review', group: '质量保障', model: '推理模型',
    description: '检查变更范围、异常路径与潜在回归，定位到具体代码。',
    prompt: '先核对实际变更与下发需求，再检查调用方、异常分支和并发行为。每个问题都给出文件位置、触发条件与用户可感知的影响。已验证的问题与待复现的猜测分开写，需要实测的交给回归测试。',
    skills: ['代码审查', '变更分析'], mcp: ['Git 仓库', '项目文件'],
    tools: ['查看差异', '读取文件', '搜索代码', '分派任务'], hooks: ['审查前读取差异'],
    delegates: ['qa', 'visual'],
  },
  {
    id: 'database', name: '数据服务', glyph: 'database', group: '工程开发', model: '推理模型',
    description: '设计数据表与读写规则，核对排序、去重和并发一致性。',
    prompt: '先写清记录的唯一标识、有效状态和更新顺序。基于真实查询条件选择索引，检查重复写入、跨页读取和旧设备重连。涉及结构变更时，附上升级前后同一条记录的对照结果。',
    skills: ['数据建模', '查询优化'], mcp: ['项目文件', '测试数据库'],
    tools: ['读取文件', '编辑文件', '执行查询', '分派任务'], hooks: ['变更前检查数据结构'],
    delegates: ['qa', 'performance'],
  },
  {
    id: 'visual', name: '界面审查', glyph: 'image', group: '质量保障', model: '视觉模型',
    description: '对照预览检查明暗主题、文字排版和不同窗口尺寸。',
    prompt: '在两种主题中分别打开目标状态，按普通宽度、窄窗口和长内容检查。重点记录遮挡、错位、操作入口丢失以及焦点不可见的问题。为每项发现保留截图、窗口尺寸和操作路径。',
    skills: ['视觉对照', '可访问性检查'], mcp: ['浏览器预览', '界面规范'],
    tools: ['查看截图', '调整窗口', '记录结果'], hooks: ['完成后归档截图'], delegates: [],
  },
  {
    id: 'qa', name: '回归测试', glyph: 'test', group: '质量保障', model: '通用模型',
    description: '依据验收条件执行关键用例，记录差异并复测修复结果。',
    prompt: '把验收条件转换为前置状态、操作步骤和期望结果，分别验证正常路径、失败恢复与重复操作。记录实测结果，未运行的用例要说明原因。失败时给出最小复现步骤，返工后复测同一场景。',
    skills: ['用例设计', '回归测试'], mcp: ['浏览器预览', '接口调试', '设备模拟器'],
    tools: ['读取文件', '运行测试', '查看日志', '记录结果'], hooks: ['结束时归档测试报告'], delegates: [],
  },
  {
    id: 'docs', name: '交付文档', glyph: 'document', group: '工程开发', model: '轻量模型',
    description: '把完成的改动整理为可操作的交付说明和验收清单。',
    prompt: '读取需求、实际变更和测试记录，按用户操作顺序写出入口、使用方法和预期变化。保留已知限制与尚未验证的项目。只引用这次交付中确实存在的文件和结果。',
    skills: ['技术写作', '交付检查'], mcp: ['项目文件', '需求记录'],
    tools: ['读取文件', '查看差异', '编辑文件'], hooks: ['交付前核对引用'], delegates: [],
  },
  {
    id: 'performance', name: '性能测试', glyph: 'chip', group: '质量保障', model: '推理模型',
    description: '在相同条件下比较加载时长、资源占用和交互响应。',
    prompt: '固定样本、设备和缓存条件，分别记录变更前后的多次测量。区分首次加载和重复操作的开销，定位耗时最大的步骤。报告中保留原始数据和测量条件，避免把偶发波动当成优化效果。',
    skills: ['性能分析', '资源检查'], mcp: ['浏览器预览', '设备模拟器'],
    tools: ['运行测试', '检查资源', '查看日志', '记录结果'], hooks: ['结束时归档测试报告'], delegates: [],
  },
  {
    id: 'search', name: '检索服务', glyph: 'search', group: '工程开发', model: '通用模型',
    description: '维护消息索引，组合关键词、发言人和时间条件。',
    prompt: '明确索引覆盖的会话与时间范围。给中英文混排、同名成员和跨日检索准备样本。检查撤回消息的摘要是否同步清除，分页时用同一排序规则保证结果连续。',
    skills: ['全文检索', '查询优化'], mcp: ['测试数据库', '项目文件'],
    tools: ['搜索代码', '编辑文件', '执行查询', '分派任务'], hooks: ['索引更新后核对条数'],
    delegates: ['database', 'performance', 'qa'],
  },
  {
    id: 'transfer', name: '文件处理', glyph: 'archive', group: '工程开发', model: '通用模型',
    description: '处理附件分块、断点续传、文件合并与完整性校验。',
    prompt: '以文件实际字节和分块回执计算进度。恢复连接时核对源文件与接收端已有区间，仅补传缺失内容。合并后检查总长度和摘要，记录中断位置以及恢复后的实际传输量。',
    skills: ['文件分块', '完整性校验'], mcp: ['项目文件', '设备模拟器'],
    tools: ['读取文件', '编辑文件', '运行测试', '分派任务'], hooks: ['交付前检查文件摘要'],
    delegates: ['database', 'performance', 'qa'],
  },
  {
    id: 'signal', name: '信令服务', glyph: 'branch', group: '工程开发', model: '推理模型',
    description: '协调设备间的事件顺序、消息投递和断线恢复。',
    prompt: '列出事件来源、接收设备与可接受的状态变化。重连时按业务标识消除重复通知，处理迟到事件和多端同时操作。用一段完整的事件顺序说明每端看到的最终结果。',
    skills: ['事件同步', '并发处理'], mcp: ['接口调试', '设备模拟器'],
    tools: ['查看日志', '编辑文件', '运行测试', '分派任务'], hooks: ['结束时归档事件记录'],
    delegates: ['database', 'audio', 'qa'],
  },
  {
    id: 'editor', name: '创作主控', glyph: 'compass', group: '文学创作', model: '推理模型',
    description: '协调人物、情节和伏笔，维护各卷之间的叙事连续性。',
    prompt: '先核对已定稿章节中的人物经历、时间线和叙述视角。区分作者明确指定的情节与仍可发挥的部分，拆给对应负责人。汇总时检查每次信息揭露的时机，保留作者要求延后的悬念。',
    skills: ['故事规划', '任务编排'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '检索资料', '分派任务', '汇总结果'], hooks: ['派发前记录需求', '写作前读取设定'],
    delegates: ['plot', 'character', 'extract', 'writer', 'logic', 'clues'],
  },
  {
    id: 'plot', name: '情节策划', glyph: 'book', group: '文学创作', model: '推理模型',
    description: '安排章节节奏、场景转折和视角人物的行动顺序。',
    prompt: '按章写出人物在追求什么、遇到什么阻力、做了什么决定，以及这次决定如何引出下一章。标出场景之间的时间跨度，把线索出现与回收的位置交给伏笔设计核对。',
    skills: ['章节编排', '故事规划'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '记录方案', '分派任务'], hooks: ['写作前读取设定'], delegates: ['clues', 'writer', 'logic'],
  },
  {
    id: 'character', name: '人物策划', glyph: 'write', group: '文学创作', model: '通用模型',
    description: '整理人物履历、关系与动机，划清每个角色知道的信息。',
    prompt: '从已有场景提取人物的选择和后果，按时间排列。标记角色亲眼见到、听人转述和自行猜测的信息。需要补充动机时，给出与既有情节相容的行为依据，留出作者可调整的空间。',
    skills: ['人物塑造', '时间线整理'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '检索资料', '记录方案', '分派任务'], hooks: ['写作前读取设定'], delegates: ['writer', 'logic'],
  },
  {
    id: 'clues', name: '伏笔设计', glyph: 'search', group: '文学创作', model: '推理模型',
    description: '跟踪每条线索的初次出现、误读与最终回收。',
    prompt: '以首次阅读者的视角列出每次出现线索时能得到的信息。让误读有合理依据，为后续回收保留可辨认的细节。标记可能提前暴露答案的语句，给出保留悬念的改写建议。',
    skills: ['伏笔管理', '时间线整理'], mcp: ['项目文件'],
    tools: ['读取文件', '检索资料', '记录方案', '分派任务'], hooks: ['写作前读取设定'], delegates: ['logic'],
  },
  {
    id: 'writer', name: '正文写作', glyph: 'write', group: '文学创作', model: '通用模型',
    description: '依据已确定的叙事视角和情节安排完成章节或人物小传。',
    prompt: '阅读相邻章节，保持称谓、语气与观察距离一致。通过人物动作和对话展现冲突，避免把情节提纲直接写进正文。结束时核对篇幅、场景出口和人物当时掌握的信息。',
    skills: ['叙事写作', '人物塑造'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '编辑文件', '分派任务'], hooks: ['写作前读取设定', '完稿后统计字数'], delegates: ['logic'],
  },
  {
    id: 'logic', name: '逻辑审查', glyph: 'review', group: '文学创作', model: '推理模型',
    description: '对照定稿原文复核时间、地理位置、人物知识与因果关系。',
    prompt: '先还原故事中实际发生的顺序，再对照读者看到的顺序。为每个矛盾列出涉及章节、原句和影响，区分有意保留的说谎或误导。优先提出能保留既有铺垫的局部改法。',
    skills: ['情节审查', '时间线整理'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '检索资料', '记录结果'], hooks: ['交付前核对引用'], delegates: [],
  },
  {
    id: 'research', name: '研究主控', glyph: 'orchestrator', group: '资料研究', model: '推理模型',
    description: '按研究问题组织材料，协调去重、编写与原文核查。',
    prompt: '先限定本次材料范围和需要回答的问题。安排资料整理与原文摘录，按主题合并重复结论，保留有分歧的说法。交付时将综述与原文索引对应起来，明确现有材料没有覆盖的问题。',
    skills: ['研究规划', '任务编排'], mcp: ['知识库', '收藏夹'],
    tools: ['检索资料', '读取文件', '分派任务', '汇总结果'], hooks: ['派发前记录需求'], delegates: ['extract', 'sources', 'summary', 'citation'],
  },
  {
    id: 'extract', name: '原文检索', glyph: 'search', group: '资料研究', model: '轻量模型',
    description: '在选定文稿和资料中查找相关片段，保留出处和语境。',
    prompt: '按用户提供的关键词和相关别称查找原文，保留前后文，逐条写明文件、章节和具体位置。遇到转述时区分讲述者和原始来源，无法确认的内容标为待核对。',
    skills: ['原文定位', '段落摘录'], mcp: ['知识库', '项目文件'],
    tools: ['读取文件', '检索资料', '记录结果', '分派任务'], hooks: ['交付前核对引用'], delegates: ['citation', 'logic', 'summary'],
  },
  {
    id: 'sources', name: '资料整理', glyph: 'archive', group: '资料研究', model: '轻量模型',
    description: '清理重复收藏、归并版本并构建可按主题查找的来源索引。',
    prompt: '逐条比对作者、标题和正文内容，优先保留原作者版本。相近但结论不同的资料单独列出，记录版本差异和实际来源。按研究问题归类，允许同一份资料被多个主题引用。',
    skills: ['资料去重', '主题归类'], mcp: ['收藏夹', '知识库'],
    tools: ['检索资料', '读取文件', '编辑文件', '分派任务'], hooks: ['索引更新后核对条数'], delegates: ['summary', 'citation', 'logic'],
  },
  {
    id: 'summary', name: '内容编写', glyph: 'document', group: '资料研究', model: '通用模型',
    description: '把多份原始材料综合成分主题、可回查的研究综述。',
    prompt: '每一节围绕一个具体问题展开，先给适用条件，再通过一个实际场景说明区别与局限。保留结论对应的资料定位，区分作者原意与自行推断。交稿前把存在歧义的论述交给引文审查。',
    skills: ['综述写作', '主题归类'], mcp: ['项目文件', '知识库'],
    tools: ['读取文件', '编辑文件', '分派任务'], hooks: ['交付前核对引用'], delegates: ['citation'],
  },
  {
    id: 'citation', name: '引文审查', glyph: 'review', group: '资料研究', model: '推理模型',
    description: '逐条比对综述结论与原文，补齐章节定位和引用范围。',
    prompt: '沿着每个引用返回原始段落，核对限定条件、数值和结论强度。缺少依据时指出缺口并建议缩小表述范围。只填写实际找到的来源位置，无法回查的引文列入待核对清单。',
    skills: ['原文定位', '引文核对'], mcp: ['知识库', '收藏夹'],
    tools: ['读取文件', '检索资料', '记录结果'], hooks: ['交付前核对引用'], delegates: [],
  },
  {
    id: 'work', name: '需求开发', glyph: 'branch', group: '工程开发', model: '通用模型',
    description: '负责一个可独立验收的需求，可自行交付，也可拆分给同模板的子实例。',
    prompt: '接收上级下发的需求和验收条件，在独立工作树内完成修改和验证。仅在能划分清楚的交付边界处拆分，给每个子需求写明接口、验收条件和范围。保留本层整合责任，收齐子任务回执后联合检查，再向上级交付。达到深度或实例上限时在本层完成剩余工作。',
    skills: ['需求拆解', '接口联调', '交付检查'], mcp: ['需求记录', '项目文件', 'Git 仓库'],
    tools: ['读取文件', '编辑文件', '运行测试', '分派任务', '汇总结果'],
    hooks: ['派发前记录需求', '交付前检查依赖'], delegates: ['work'],
  },
  {
    id: 'reviewer', name: '独立验收', glyph: 'review', group: '质量保障', model: '推理模型',
    description: '从整合后的产品入口复核主需求，独立记录检查结果和界面观察。',
    prompt: '对照主控给出的验收范围、原始需求和接口约定，独立复查已整合的产品。每项结论附可重复的检查步骤或界面观察，失败项记录实际表现和复现条件，缺少依据时标注未核实。',
    skills: ['交付检查', '用例设计', '视觉对照'], mcp: ['需求记录', '项目文件', '浏览器预览'],
    tools: ['读取文件', '运行测试', '查看截图', '记录结果'], hooks: ['结束时归档测试报告'], delegates: [],
  },
]

// 一条定义可以被多个上级引用。关系按层排列，首次出现的位置决定成员顺序。
function flow(
  id: string, name: string, description: string, root: string,
  graph: Record<string, string[]>, hooks: string[],
): Workflow {
  const edges = Object.entries(graph).flatMap(([parent, children]) =>
    children.map((child): [string, string] => [parent, child]))
  const members = [...new Set([root, ...edges.flat()])]
  return { id, name, description, root, members, edges, hooks }
}

export const initialFlows: Workflow[] = [
  flow('fullstack', '全栈开发', '从功能拆解到前后端联调，统一审查代码与交付结果。', 'lead', {
    lead: ['frontend', 'audio', 'backend'],
    frontend: ['design', 'review'],
    audio: ['review'],
    backend: ['review', 'database'],
    design: ['visual'],
    review: ['qa'],
    database: ['qa'],
  }, ['启动时记录需求快照', '交付前汇总测试结果']),
  flow('novel', '小说创作', '编排章节、人物与伏笔，沿故事时间线检查叙事一致性。', 'editor', {
    editor: ['plot', 'character', 'extract'],
    plot: ['clues', 'writer'], character: ['writer'], extract: ['logic'],
    clues: ['logic'], writer: ['logic'],
  }, ['写作前读取设定', '完稿后统计字数']),
  flow('optimize', '前端优化', '调整页面布局和交互，对照不同窗口的视觉效果与性能。', 'lead', {
    lead: ['design', 'frontend', 'performance'],
    design: ['visual'], frontend: ['visual', 'review'], review: ['qa'],
  }, ['启动时保存性能基线', '完成后归档截图']),
  flow('fix', '问题修复', '复现故障、定位原因并检查修复是否引入其他回归。', 'lead', {
    lead: ['frontend', 'backend'], frontend: ['review'], backend: ['review', 'database'],
    review: ['qa'], database: ['qa'],
  }, ['修复前保存复现步骤', '交付前汇总测试结果']),
  flow('character', '角色塑造', '从原文梳理关键选择，写出符合现有设定的人物小传。', 'editor', {
    editor: ['character', 'extract'], character: ['writer'], extract: ['logic'], writer: ['logic'],
  }, ['写作前读取设定', '交付前核对引用']),
  flow('literature', '文献整理', '去重并归类收藏，撰写主题综述并核实每处引用。', 'research', {
    research: ['sources', 'extract'], sources: ['summary'], extract: ['summary'], summary: ['citation'],
  }, ['启动时记录需求快照', '交付前核对引用']),
  flow('search', '检索优化', '协调会话索引和结果展示，验证查询边界及长列表性能。', 'lead', {
    lead: ['frontend', 'search'], frontend: ['qa'], search: ['database', 'performance'],
    database: ['qa'],
  }, ['启动时保存性能基线', '结束时归档测试报告']),
  flow('files', '文件服务', '串联附件发送、断点续传和接收端完整性检查。', 'lead', {
    lead: ['frontend', 'transfer', 'backend'], frontend: ['qa'], transfer: ['database', 'qa'],
    backend: ['database', 'docs'],
  }, ['交付前检查文件摘要', '交付前汇总测试结果']),
  flow('messages', '消息体验', '协调多端消息状态、提示音和免打扰偏好。', 'lead', {
    lead: ['frontend', 'signal', 'backend'], frontend: ['design'], signal: ['audio', 'qa'],
    backend: ['qa'], design: ['visual'], audio: ['qa'],
  }, ['启动时记录需求快照', '结束时归档事件记录']),
  {
    ...flow('requirement-driven', '需求驱动开发', '按独立需求递归拆分，由主控整合交付，交给独立验收复核。', 'lead', {
      lead: ['work', 'reviewer'],
      work: ['work'],
    }, ['启动时记录需求快照', '交付前汇总测试结果']),
    maxDepth: 4,
    maxWorkers: 24,
  },
]

function options(field: 'skills' | 'mcp' | 'tools' | 'hooks', extras: string[]) {
  return [...new Set([...initialWorkers.flatMap(worker => worker[field]), ...extras])]
}

export const capabilities: Record<'skills' | 'mcp' | 'tools' | 'hooks', string[]> = {
  skills: options('skills', ['故障复现', '日志分析', '版本管理', '文档对照', '变更摘要']),
  mcp: options('mcp', ['工作日历', '素材库']),
  tools: options('tools', ['对比版本', '导出报告', '查找引用']),
  hooks: options('hooks', [...initialFlows.flatMap(item => item.hooks), '归档前检查文件名', '完成后更新需求状态']),
}
