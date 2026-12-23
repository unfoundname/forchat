import type { Definition, Edge, Workflow } from './types'
import type { WorkflowSnapshot } from './versions'

// Keep topology and the configuration changes that led to each release together.
// Definitions absent from edits are unchanged across those releases.
type Revision = {
  graph: Record<string, string[]>
  hooks: string[]
  note: string
  edits?: Record<string, Partial<Omit<Definition, 'id'>>>
}

const history: Record<string, [Revision, Revision, string]> = {
  fullstack: [
    {
      graph: { lead: ['frontend', 'backend', 'performance'], frontend: ['qa'], backend: ['qa'] },
      hooks: ['启动时保存性能基线'],
      note: '前后端并行开发，主控单独安排性能测试，两个模块共用回归测试。',
      edits: {
        lead: {
          model: '通用模型', skills: ['任务编排'], mcp: ['项目文件'],
          tools: ['读取文件', '分派任务', '汇总结果'], hooks: [],
          prompt: '按页面和接口拆分任务，约定请求参数和返回结构。让前后端分别验证主要路径，再比较改动前后的响应时间。',
        },
        frontend: {
          model: '轻量模型', tools: ['读取文件', '编辑文件', '分派任务'], hooks: [],
          prompt: '根据接口样例完成页面，整理一次成功操作的输入与输出，交给回归测试验证。',
        },
      },
    },
    {
      graph: {
        lead: ['frontend', 'backend'], frontend: ['design', 'review'],
        backend: ['review', 'database', 'docs'], design: ['docs'], review: ['qa'], database: ['qa'],
      },
      hooks: ['启动时记录需求快照', '归档前检查文件名'],
      note: '增加交互设计、代码审查、数据服务和交付文档。移出独立性能测试，按需求快照核对接口与交付说明。',
      edits: {
        lead: {
          model: '通用模型', skills: ['需求拆解', '任务编排'], mcp: ['项目文件', 'Git 仓库'],
          tools: ['读取文件', '查看差异', '分派任务', '汇总结果'], hooks: ['派发前记录需求'],
          prompt: '先对齐页面与接口约定，再分派前后端开发。汇总交互方案和接口文档，检查代码审查与回归测试是否覆盖原始需求。',
        },
        review: {
          model: '通用模型', tools: ['查看差异', '读取文件', '分派任务'], hooks: [],
          prompt: '对照需求快照查看前后端差异，检查参数、响应字段和错误处理。把需要复现的场景交给回归测试。',
        },
      },
    },
    '拆出音频处理，交互设计改派界面审查，移出交付文档。主控与代码审查切换至推理模型，交付前统一汇总测试结果。',
  ],
  novel: [
    {
      graph: { editor: ['plot', 'writer'], writer: ['logic'] },
      hooks: ['完稿后统计字数'],
      note: '主控分别安排情节与正文，完稿后检查因果关系。',
    },
    {
      graph: {
        editor: ['plot', 'character', 'extract'], plot: ['writer'], character: ['writer'],
        extract: ['citation'], writer: ['logic'],
      },
      hooks: ['写作前读取设定', '交付前核对引用'],
      note: '加入人物策划和原文检索，核对前卷引用后再定稿。',
      edits: { plot: {
        model: '通用模型', tools: ['读取文件', '检索资料', '分派任务'], hooks: [],
        prompt: '逐章整理关键冲突，对照上一卷的情节安排转折，为正文写作保留明确的场景入口。',
      } },
    },
    '新增伏笔设计，原文检索结果直接交给逻辑审查，移出引文审查。恢复完稿字数统计。',
  ],
  optimize: [
    {
      graph: { lead: ['frontend', 'qa'], frontend: ['design'] },
      hooks: ['完成后归档截图'],
      note: '由前端协调交互设计，主控安排常用窗口尺寸的回归测试。',
    },
    {
      graph: { lead: ['frontend', 'performance'], frontend: ['design', 'visual', 'qa'], design: ['docs'] },
      hooks: ['启动时保存性能基线'],
      note: '加入性能测试和界面审查，交互设计将调整记录交给交付文档。',
      edits: { frontend: {
        model: '视觉模型', tools: ['读取文件', '编辑文件', '查看截图', '分派任务'], hooks: [],
        prompt: '按交互设计稿调整布局，记录宽窄两套窗口的结果。让界面审查复核截图，再安排关键操作回归。',
      } },
    },
    '主控直接派发交互设计，用代码审查替换交付文档。前端恢复类型检查，完成后归档截图。',
  ],
  fix: [
    {
      graph: { lead: ['frontend', 'backend', 'qa'] },
      hooks: ['结束时归档测试报告'],
      note: '分开排查前端与后端，主控安排回归并留存报告。',
    },
    {
      graph: { lead: ['frontend', 'backend', 'review'], backend: ['docs'], review: ['qa'] },
      hooks: ['修复前保存复现步骤'],
      note: '修复前保留复现步骤，增加独立代码审查和后端变更说明。',
      edits: { backend: {
        model: '推理模型', tools: ['读取文件', '查看日志', '编辑文件', '分派任务'], hooks: [],
        prompt: '沿复现步骤检查接口日志，修复第一个出现偏差的分支。把异常条件和修复前后的响应交给交付文档。',
      } },
    },
    '前后端分别发起审查，数据服务接手写入一致性核查，移出交付文档，最终合并复测结果。',
  ],
  character: [
    {
      graph: { editor: ['character', 'writer'] },
      hooks: ['完稿后统计字数'],
      note: '先整理人物经历，再根据关键选择编写小传。',
    },
    {
      graph: { editor: ['character', 'plot'], character: ['writer'], plot: ['writer'], writer: ['logic'] },
      hooks: ['写作前读取设定'],
      note: '人物与情节策划共同提供素材，补充小传的逻辑审查。',
      edits: { character: {
        model: '推理模型', tools: ['读取文件', '记录方案', '分派任务'], hooks: [],
        prompt: '结合情节策划提供的转折，说明每次选择背后的动机。把影响角色关系的事件交给正文写作。',
      } },
    },
    '用原文检索替换情节策划，逻辑审查同时接收原文和小传，交付前逐条核对引文。',
  ],
  literature: [
    {
      graph: { research: ['extract', 'summary'] },
      hooks: ['启动时记录需求快照'],
      note: '研究主控按问题组织摘录和综述。',
    },
    {
      graph: { research: ['sources', 'summary'], sources: ['logic'], summary: ['citation'] },
      hooks: ['交付前核对引用'],
      note: '加入资料去重与逻辑审查，综述成稿后单独核实引文。',
      edits: { sources: {
        model: '通用模型', tools: ['检索资料', '读取文件', '对比版本', '分派任务'], hooks: [],
        prompt: '比对标题、作者与版本，将相互矛盾的来源交给逻辑审查，按可核实的出处列出材料清单。',
      } },
    },
    '恢复原文检索与需求快照，资料整理和摘录共同供稿，引文审查统一核实来源。',
  ],
  search: [
    {
      graph: { lead: ['frontend', 'search'] },
      hooks: ['启动时记录需求快照'],
      note: '同步开发关键词索引与结果页。',
    },
    {
      graph: { lead: ['frontend', 'search'], search: ['qa'], frontend: ['review'], review: ['qa'] },
      hooks: ['结束时归档测试报告'],
      note: '前端加入代码审查，回归测试统一验证索引和页面样例。',
      edits: { search: {
        model: '轻量模型', tools: ['搜索代码', '编辑文件', '分派任务'], hooks: [],
        prompt: '建立关键词与发言人组合条件，将固定样本的预期顺序交给回归测试。',
      } },
    },
    '检索服务引入数据服务与性能测试，前端直接安排回归。保存优化前的性能基线。',
  ],
  files: [
    {
      graph: { lead: ['frontend', 'backend'], backend: ['database'] },
      hooks: ['启动时记录需求快照'],
      note: '前后端约定上传流程，数据服务记录收件状态。',
    },
    {
      graph: {
        lead: ['frontend', 'transfer', 'backend'], frontend: ['qa'],
        transfer: ['performance'], backend: ['database'],
      },
      hooks: ['启动时保存性能基线', '交付前检查文件摘要'],
      note: '拆出文件处理与性能测试，前端负责回归，合并文件后检查摘要。',
      edits: { transfer: {
        model: '推理模型', tools: ['读取文件', '编辑文件', '查看日志', '分派任务'], hooks: [],
        prompt: '比对上传日志与分块回执，把不同分块大小下的重传量交给性能测试复核。',
      } },
    },
    '文件处理改为核对分块记录和断点续传结果，后端补充交付文档，交付前汇总测试结果。',
  ],
  messages: [
    {
      graph: { lead: ['frontend', 'backend'], frontend: ['qa'] },
      hooks: ['结束时归档测试报告'],
      note: '联调消息收发，验证前端未读提示。',
    },
    {
      graph: {
        lead: ['frontend', 'signal', 'backend'], signal: ['qa'], backend: ['qa'],
        frontend: ['review'], review: ['qa'],
      },
      hooks: ['结束时归档事件记录'],
      note: '新增信令服务，按事件顺序检查多端消息投递，前端先做代码审查。',
      edits: { signal: {
        model: '通用模型', tools: ['查看日志', '编辑文件', '分派任务'], hooks: [],
        prompt: '按接收时间整理设备日志，标记离线重连后的重复投递，将复现步骤交给回归测试。',
      } },
    },
    '前端改由交互设计和界面审查核对提醒样式，信令服务派发音频处理，启动时保存免打扰偏好快照。',
  ],
}

export function seedVersions(flow: Workflow, workers: Definition[]): WorkflowSnapshot[] {
  const revisions = history[flow.id]
  if (!revisions) return []
  const [first, second, latestNote] = revisions
  const library = new Map(workers.map(worker => [worker.id, worker]))
  function snapshot(
    sample: number, version: string, at: string, note: string, revision?: Revision,
  ): WorkflowSnapshot {
    let definition = flow
    if (revision) {
      const edges = Object.entries(revision.graph).flatMap(([from, targets]) =>
        targets.map((to): Edge => [from, to]))
      definition = { ...flow, edges, members: [...new Set([flow.root, ...edges.flat()])], hooks: revision.hooks }
    }
    const members = definition.members.map(id => ({ ...library.get(id)!, ...revision?.edits?.[id] }))
    const previousVersion = sample>1 ? '1.' + (sample+1) + '.0' : undefined
    const key = (value:string) => 'example:'+flow.id+'@'+value
    return structuredClone({
      version, at, note, sample, flow: definition, workers: members, workflowId:flow.id,
      revisionId:key(version), previousVersion, previousRevisionId:previousVersion && key(previousVersion),
    })
  }
  return [
    snapshot(1, '1.3.0', '2026-11-18T03:20:00.000Z', first.note, first),
    snapshot(2, '1.4.0', '2026-11-29T07:10:00.000Z', second.note, second),
    snapshot(3, '1.5.0', '2026-12-11T08:42:00.000Z', latestNote),
  ]
}
