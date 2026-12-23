import type { Sample } from './sessionSamples'
import { historyRuns } from './history'
import type { GlyphName as Glyph } from '../shared/Glyph'

export type State = 'running' | 'done' | 'waiting'
export type RunStatus='running'|'review'|'done'|'queued'|'paused'|'failed'|'stopped'|'feedback'
export type RunEvent={at:number; kind:'start'|'pause'|'resume'|'stop'|'message'|'stop-worker'|'replace-worker'|'retry'|'check'|'failure'|'pass'|'queued'; text:string; workerId?:string; delivery?:number;previousError?:string}
export type Evidence={label:string; detail:string; status:'pass'|'fail'|'pending'; workerId?:string}

export interface Worker {
  id: string
  parent?: string
  definitionId?: string
  requirementId?: string
  checks?: string[]
  delivery?:number
  auxiliary?:boolean
  inputIds?:string[]
  stopped?:boolean
  error?:string
  name: string
  task: string
  instruction: string
  action: string
  glyph: Glyph
  state: State
}

export interface Run {
  id: string
  title: string
  project: string
  workflow: string
  workflowId: string
  branch?: string
  elapsed: number
  status:RunStatus
  phase?:'checking'
  events?:RunEvent[]
  checks?:Evidence[]
  error?:string
  baseRunId?:string
  retryOf?:string
  retriedBy?:string
  startedAt?:number
  pausedAt?:number
  pausedMs?:number
  endedAt?:number
  position?:number
  acceptance?:string[]
  queuedBehind?:string
  workers: Worker[]
  sessionId?:string
  projectId?:string
  source?:{sessionId:string;messageId:string;attachmentIds:string[]}
  requestId?:string
  submittedAt?:number
  deliveredAt?:number
  workflowVersion?:string
  sample?:Sample
  revisionOf?:string
  supersededBy?:string
}

export type InstanceState=State|'stopped'|'failed'|'queued'|'paused'
export function instanceState(run:Run,worker:Worker):InstanceState {
  if(worker.stopped)return 'stopped'
  if(worker.error)return 'failed'
  if(worker.state==='done')return 'done'
  const {status}=run
  return status==='queued'||status==='paused'||status==='stopped'?status:worker.state
}

type Entry = [glyph: Glyph, state: State, name: string, task: string, action: string, instruction: string]

// 模拟数据按层排列，同一位置的实例在不同运行中有独立的标识。
function run(info: Omit<Run, 'workers'>, entries: Entry[]): Run {
  const parents = [-1, 0, 0, 0, 1, 2, 3, 4, 6]
  const id = (i: number) => `${info.id}-w${i + 1}`
  const workers = entries.map(([glyph, state, name, task, action, instruction], i) => ({
    id: id(i), parent: i ? id(parents[i]) : undefined,
    glyph, state, name, task, action, instruction,
  }))
  return { ...info, workers }
}

export const runs: Run[] = [
  run({
    id: 'voice', title: '语音通话功能接入', project: '回声通讯', workflowId: 'fullstack', workflow: '全栈开发',
    branch: 'feat/voice-call', elapsed: 1096, status: 'running',
  }, [
    ['control', 'running', '项目主控', '接入语音通话', '协调音频与信令联调', '在私聊窗口接入一对一语音通话。将紧凑的通话栏放在窗口顶部。双方都可以挂断，切换会话时保持通话，结束后在消息流里显示通话时长。'],
    ['browser', 'done', '前端开发', '实现通话面板', '通话面板已接入', '在聊天工具栏增加语音入口，沿用当前窗口显示来电和通话状态。切换到其他会话时保留一个可返回的通话条。'],
    ['audio', 'running', '音频处理', '接入双向音频', '调试麦克风切换', '接通后建立双向音频通道。通话中允许静音和切换麦克风，挂断时释放设备，避免持续占用。'],
    ['server', 'running', '后端开发', '维护通话状态', '同步两端通话记录', '让双方看到一致的邀请、接通和挂断状态。接通后开始计时，结束时只写入一条通话记录。'],
    ['design', 'done', '交互设计', '完善来电交互', '已覆盖四种通话状态', '补齐来电、拨号、通话中与已结束四种状态，确保接听和挂断操作在窄窗口里也能直接找到。'],
    ['headset', 'running', '音频测试', '验证设备切换', '复测耳机断开场景', '用两个客户端建立通话，依次验证静音、切换输入设备和拔出耳机后的收音表现，记录中断时长。'],
    ['terminal', 'running', '信令服务', '处理断线重连', '处理重复挂断事件', '为每次呼叫分配独立标识。断线重连时恢复有效会话，收到重复挂断事件时忽略已结束的呼叫。'],
    ['review', 'done', '界面审查', '审查通话界面', '深浅色外观检查通过', '分别在深浅色模式下检查来电面板和通话条，重点核对联系人长名称、计时文字与操作按钮是否重叠。'],
    ['test', 'waiting', '接口测试', '验证信令顺序', '等待信令服务就绪', '待信令服务就绪后，模拟双方同时挂断和重连后再次挂断，确认聊天记录中只保留一次结束时间。'],
  ]),
  ...historyRuns,
  run({
    id: 'harbor', title: '第二卷大纲梳理', project: '雾港来信', workflowId: 'novel', workflow: '小说创作',
    elapsed: 737, status: 'running',
  }, [
    ['compass', 'running', '创作主控', '整理第二卷大纲', '统筹三条故事线', '把第二卷整理为十二章，以失踪的邮差为主线，串起灯塔和旧船厂两条支线。卷末揭开寄信地点，保留寄信人的悬念。'],
    ['book', 'running', '情节策划', '安排章节节奏', '调整第七章转折', '逐章列出视角人物、核心冲突和结尾悬念。第七章安排一次误判，让调查暂时转向旧船厂。'],
    ['search', 'done', '资料整理', '核对港口设定', '港区路线已核对', '整理第一卷写过的码头、灯塔和船厂位置，标清涨潮后哪些路无法通行，给第二卷追踪场景留出合理时间。'],
    ['write', 'running', '人物策划', '补全人物动机', '推敲守塔人的证词', '列出邮差失踪前夜每个人知道什么，重点说明守塔人为什么要隐瞒最后一次见面。'],
    ['write', 'running', '伏笔设计', '安排信封线索', '整理邮戳出现顺序', '安排旧邮戳在第三、第七和第十二章各出现一次，每次提供不同信息，最后一次让读者推断出寄信地点。'],
    ['book', 'done', '设定核对', '复核潮汐时间', '已修正两处时间冲突', '把第一卷的潮汐表与港区地图对照，核实从旧船厂步行去灯塔的可行时段。'],
    ['search', 'done', '原文检索', '摘录初次证词', '已标注原文章节', '找出守塔人第一次接受询问的原文，保留上下文并注明章节，区分他亲眼见到的事和转述的消息。'],
    ['review', 'waiting', '悬念审查', '排查提前泄底', '等待伏笔清单', '沿读者的阅读顺序检查三次线索，指出哪些信息会让人过早推断出寄信人。'],
    ['review', 'done', '逻辑审查', '核查证词冲突', '已列出证词差异', '逐句对照守塔人和渡船司机的说法，标记对末班船时间描述不一致的地方。'],
  ]),
  run({
    id: 'portfolio', title: '作品集移动端适配', project: '个人站点', workflowId: 'optimize', workflow: '前端优化',
    branch: 'fix/mobile-gallery', elapsed: 386, status: 'running',
  }, [
    ['orchestrator', 'running', '项目主控', '适配移动端', '汇总小屏预览结果', '优化作品集在手机上的阅读体验。保留桌面端布局，让不同尺寸的图片按原比例显示，进入详情再返回时保留浏览位置。'],
    ['design', 'running', '布局设计', '优化小屏布局', '调整横图展示比例', '窄屏下将双栏改为单栏，图片按原比例显示。保持作品名与图片的对应关系，避免标题压住图像。'],
    ['browser', 'running', '交互开发', '恢复浏览位置', '调试返回定位', '从作品详情返回时定位到刚刚浏览的作品，处理图片延迟加载引起的页面偏移。'],
    ['server', 'done', '资源优化', '缩减图片体积', '已生成自适应资源', '按展示宽度为封面生成多种尺寸，手机端只加载合适的版本，保留全部原图。'],
    ['browser', 'running', '样式开发', '调整图文间距', '检查长标题换行', '为单栏列表设定一致的作品间距，长标题允许自然换行，年份与第一行对齐。'],
    ['test', 'waiting', '交互测试', '验证返回位置', '等待定位逻辑更新', '分别从列表中段和末尾进入作品详情，使用浏览器返回，确认刚才浏览的作品仍位于可见区域。'],
    ['image', 'done', '图片处理', '生成封面缩图', '已输出三档缩图', '为每张作品封面生成三档缩图，沿用文件名和目录结构，将图片尺寸写入资源清单。'],
    ['review', 'waiting', '视觉审查', '检查窄屏排版', '等待样式预览', '对照手机和桌面预览，重点检查超长标题、极宽横图和竖版海报是否发生裁切。'],
    ['chip', 'done', '性能测试', '核对资源加载', '缩图加载检查通过', '检查手机首屏加载的图片尺寸和数量，确认屏幕外的原图没有被提前下载。'],
  ]),
  run({
    id: 'sources', title: '离线协作资料整理', project: '研究笔记', workflowId: 'literature', workflow: '文献整理',
    elapsed: 842, status: 'review',revisionOf:'sources-v1',
    acceptance:['按主题归类并去除重复来源','每一节补充多人编辑的具体例子','补齐本地存储与重连后的恢复步骤'],
    checks:[{label:'来源去重',status:'pass',detail:'示例索引保留 18 篇原文',workerId:'sources-w2'},
      {label:'章节复核',status:'pass',detail:'三个主题均有独立案例',workerId:'sources-w4'}],
  }, [
    ['orchestrator', 'done', '研究主控', '整理离线协作资料', '综述与索引已生成', '梳理收藏夹里的离线协作资料，按冲突合并、版本同步和本地存储归类，写一份附原文链接的综述。'],
    ['search', 'done', '文献检索', '合并重复资料', '已保留十八篇原文', '按文章标题和作者合并重复收藏，优先保留作者发布的版本。'],
    ['document', 'done', '内容编写', '撰写主题综述', '已完成三节综述', '按三个主题归纳各方案的取舍，每节选一个多人编辑时的具体例子。'],
    ['review', 'done', '引文审查', '核对引用来源', '原文链接均可访问', '逐条核对综述中的结论与原文，补齐缺失的章节定位。'],
  ]),
  run({
    id:'sources-v1',title:'离线协作资料初稿',project:'研究笔记',workflowId:'literature',workflow:'文献整理',
    elapsed:526,status:'done',acceptance:['按主题归类并去除重复来源','区分冲突合并和版本同步'],
    checks:[{label:'来源去重',status:'pass',detail:'示例索引保留 18 篇原文',workerId:'sources-v1-w2'}],
  },[
    ['orchestrator','done','研究主控','编写离线协作初稿','初稿已归档','合并重复的文章，先围绕冲突合并和版本同步写一份简短初稿。'],
    ['search','done','文献检索','收集原始资料','去重得到 18 篇原文','合并指向同一篇原文的转载。'],
    ['write','done','内容编写','概括两种协作问题','两节内容已汇总','区分同一文档中的并发编辑和多设备间的记录同步。'],
  ]),
  run({
    id: 'unread', title: '未读消息计数修复', project: '回声通讯', workflowId: 'fix', workflow: '问题修复',
    branch: 'fix/unread-count', elapsed: 523, status: 'review',
  }, [
    ['control', 'done', '项目主控', '修复未读计数', '多端复测完成', '处理电脑端读完消息后手机仍显示未读的问题，确保两端重新联网后计数一致。'],
    ['database', 'done', '数据排查', '定位计数偏差', '已定位重复更新', '对照两台设备的已读位置，找出离线期间重复增加未读计数的原因。'],
    ['server', 'done', '后端开发', '同步已读位置', '已统一已读位置', '同步时以最近的已读位置为准，避免旧设备上线后覆盖新记录。'],
    ['test', 'done', '回归测试', '验证离线同步', '四组场景全部通过', '分别验证两端先后离线、同时在线和交替重连后的未读数。'],
  ]),
  run({
    id: 'lighthouse', title: '灯塔人物小传', project: '雾港来信', workflowId: 'character', workflow: '角色塑造',
    elapsed: 654, status: 'done',
  }, [
    ['compass', 'done', '创作主控', '编写守塔人小传', '人物小传已归档', '按入职、海难、调任三段经历整理守塔人的生平，保留第一卷中他与邮差的关系。'],
    ['search', 'done', '原文检索', '梳理出场片段', '出场片段已归类', '提取第一卷中守塔人出场的章节，按故事发生时间排序。'],
    ['write', 'done', '人物写作', '完成小传初稿', '已写入人物档案', '从守塔人的三次选择写出性格转变，控制在一千字内。'],
    ['review', 'done', '设定审查', '复核人物年龄', '时间线核对通过', '对照海难年份复核守塔人入职和调任时的年龄。'],
  ]),
  run({
    id: 'archive', title: '文章归档页更新', project: '个人站点', workflowId: 'optimize', workflow: '前端优化',
    branch: 'feat/archive', elapsed: 1242, status: 'done',
  }, [
    ['control', 'done', '项目主控', '更新文章归档', '归档页已交付', '按年份倒序组织文章归档页，每年显示文章总数，保留已有文章链接。'],
    ['archive', 'done', '数据整理', '汇总年度文章', '文章索引已更新', '从文章元数据中提取发布日期，排除草稿后按年份生成索引。'],
    ['browser', 'done', '前端开发', '实现年份导航', '已接入年份索引', '点击年份后滚动到对应的文章列表，并保留可分享的地址。'],
    ['test', 'done', '链接测试', '验证历史链接', '历史地址全部有效', '抽查每年首尾两篇文章，确认从旧地址仍可进入原文。'],
  ]),
]
