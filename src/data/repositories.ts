import { extendEcho } from './history'

export interface Patch {
  path: string
  before: string
  after: string
  runId: string
  workerId: string
}

export interface Commit {
  hash: string
  title: string
  time: string
  files: Patch[]
}

export interface Branch {
  name: string
  base?: string
  changes: Patch[]
  commits: Commit[]
}

export interface Repository {
  id: string
  project: string
  path: string
  summary: string
  branches: Branch[]
}

function patch(runId: string, instance: number, path: string, before: string, after: string): Patch {
  return { runId, workerId: `${runId}-w${instance}`, path, before, after }
}

function commit(hash: string, title: string, time: string, ...files: Patch[]): Commit {
  return { hash, title, time, files }
}

const callBar = `import { useCall } from './useCall'
import { CallTimer } from './CallTimer'

export function CallBar() {
  const call = useCall()
  if (!call) return null

  return (
    <header className="call-bar">
      <span>{call.peer.name}</span>
      <CallTimer start={call.startedAt} />
      <button onClick={call.end}>挂断</button>
    </header>
  )
}`

const seeds: Repository[] = [
  {
    id: 'echo',
    project: '回声通讯',
    path: 'D:\\Projects\\echo',
    summary: '桌面与移动端即时通讯应用，支持私聊、语音通话和多端消息同步。',
    branches: [
      {
        name: 'feat/voice-call',
        base: 'f30c7a8',
        changes: [
          patch('voice', 2, 'src/call/CallBar.tsx', callBar,
`import { useCall } from './useCall'
import { CallTimer } from './CallTimer'

export function CallBar() {
  const call = useCall()
  if (!call) return null

  return (
    <header className="call-bar compact">
      <button onClick={call.openChat}>
        {call.peer.name}
      </button>
      <CallTimer start={call.startedAt} />
      <button onClick={call.toggleMute}>
        {call.muted ? '取消静音' : '静音'}
      </button>
      <button onClick={call.end}>挂断</button>
    </header>
  )
}`),
          patch('voice', 5, 'src/call/CallBar.css',
`.call-bar {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 20px;
}`,
`.call-bar {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 20px;
}

.call-bar.compact {
  gap: 12px;
  padding: 6px 16px;
}

.call-bar button:first-child {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}`),
          patch('voice', 3, 'src/audio/switchInput.ts', '',
`export async function switchInput(
  sender: RTCRtpSender,
  deviceId: string,
) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { deviceId: { exact: deviceId } },
  })
  const [next] = stream.getAudioTracks()
  const previous = sender.track
  next.enabled = previous?.enabled ?? true
  try {
    await sender.replaceTrack(next)
    previous?.stop()
  } catch (error) {
    next.stop()
    throw error
  }
}`),
          patch('voice', 7, 'server/calls/hangup.ts',
`export async function hangup(id: string) {
  await calls.finish(id)
  await notifyPeers(id, 'ended')
}`,
`export async function hangup(id: string) {
  const changed = await calls.finishIfActive(id)
  if (!changed) return

  await notifyPeers(id, 'ended')
}`),
          patch('voice', 4, 'server/messages/callRecord.ts',
`export function callRecord(call: EndedCall) {
  return {
    type: 'voice',
    endedAt: call.endedAt,
  }
}`,
`export function callRecord(call: EndedCall) {
  const duration = call.endedAt - call.startedAt
  return {
    type: 'voice',
    callId: call.id,
    endedAt: call.endedAt,
    durationSeconds: Math.floor(duration / 1000),
  }
}`),
        ],
        commits: [
          commit('2bd79f1', '接入窗口顶部的通话栏', '14:32',
            patch('voice', 2, 'src/call/CallBar.tsx', '', callBar),
            patch('voice', 2, 'src/App.tsx', 'return <Chat />',
`return (
  <main>
    <CallBar />
    <Chat />
  </main>
)`)),
          commit('a36c45e', '从接通时刻开始计时', '14:27',
            patch('voice', 4, 'server/calls/accept.ts',
`call.state = 'connected'
await calls.save(call)`,
`call.state = 'connected'
call.startedAt = Date.now()
await calls.save(call)`)),
          commit('d27290b', '为每次呼叫生成独立标识', '14:22',
            patch('voice', 7, 'server/calls/invite.ts',
              'const id = chat.id', 'const id = crypto.randomUUID()')),
        ],
      },
      {
        name: 'fix/unread-count',
        base: '120c2fa',
        changes: [],
        commits: [
          commit('ef519e3', '补充旧设备重新上线的回归测试', '11:16',
            patch('unread', 4, 'tests/readPosition.test.ts', '',
`it('旧设备重连后保留较新的位置', () => {
  const position = mergePosition(125, 97)
  expect(position).toBe(125)
})`)),
          commit('630efaf', '保留两端较新的已读位置', '11:12',
            patch('unread', 3, 'server/messages/mergePosition.ts',
`export function mergePosition(local: number, remote: number) {
  return remote
}`,
`export function mergePosition(local: number, remote: number) {
  return Math.max(local, remote)
}`)),
        ],
      },
      {
        name: 'main',
        changes: [],
        commits: [
          commit('07a1ecc', '记录离线重连前后的已读位置', '10:58',
            patch('unread', 2, 'docs/未读计数.md', '',
`# 复现步骤

手机停在第 97 条消息时断网。
电脑读到第 125 条后，手机重新上线。
服务端的已读位置回到了 97，电脑上再次出现 28 条未读。`)),
          commit('f30c7a8', '整理双端同步测试场景', '10:52',
            patch('unread', 4, 'tests/readCases.ts',
              "export const cases = ['两端在线']",
`export const cases = [
  '两端在线',
  '手机离线',
  '电脑离线',
  '交替重连',
]`)),
          commit('120c2fa', '提取已读位置合并逻辑', '10:47',
            patch('unread', 3, 'server/messages/mergePosition.ts', '',
`export function mergePosition(local: number, remote: number) {
  return remote
}`)),
          commit('c39acf7', '区分不同设备的已读记录', '10:45',
            patch('unread', 2, 'server/messages/readLog.ts',
              'log({ chatId, position })', 'log({ chatId, deviceId, position })')),
        ],
      },
    ],
  },
  {
    id: 'harbor',
    project: '雾港来信',
    path: 'D:\\Writing\\雾港来信',
    summary: '一部围绕失踪邮差展开的悬疑小说，收录各卷大纲、人物档案和港口设定。',
    branches: [
      {
        name: 'draft/volume-2',
        base: 'a5c7169',
        changes: [
          patch('harbor', 2, '第二卷/第七章.md',
`# 第七章　旧船厂

分拣员撬开账房的抽屉，找到了那枚邮戳。
她带着邮戳回到邮局。`,
`# 第七章　旧船厂的戳记

分拣员撬开账房的抽屉，找到了那枚邮戳。
她往手背上一按。印泥已经干了，皮肤上只留下一圈凹痕。
靠近拇指的地方，圆弧断了一小截。

她把信封收回口袋，请看门人拿出邮差失踪那晚的值班簿。`),
          patch('harbor', 5, '第二卷/伏笔/缺口.md', '',
`# 旧邮戳

第三章，湿信封晾干后露出外圈的缺口。
第七章，账房里的邮戳也有缺口，暂时不比对方向。
第十二章，灯塔代收簿上的残弧终于与信封重合。`),
          patch('harbor', 4, '第二卷/人物/守塔人.md',
            '守塔人没有见过邮差。', '守塔人替邮差照看过邮袋，却答应不向人提起那次来访。'),
        ],
        commits: [
          commit('bc6a8d2', '修正石堤通行时间', '14:30',
            patch('harbor', 6, '设定/潮汐.md',
              '末班船离港时石堤已经没入水下。', '末班船提前离港，半个钟头后潮水才漫过石堤。')),
          commit('718afac', '对照守塔人与渡船司机的证词', '14:26',
            patch('harbor', 9, '第二卷/证词.md', '',
`# 末班船

守塔人说邮差赶上了船。他只听见一声汽笛，没有看见人登船。
渡船司机说大雾来得早，他提前收了缆。`)),
        ],
      },
      {
        name: 'main',
        changes: [],
        commits: [
          commit('e2985d3', '补全守塔人调任后的生活', '昨天 17:45',
            patch('lighthouse', 3, '人物/守塔人.md',
              '三十二岁，他主动调回雾港。', '三十二岁，他主动调回雾港。每天落潮，邮差便推车过来，坐在台阶上等他煮好茶。')),
          commit('a5c7169', '核对海难与调任年份', '昨天 17:41',
            patch('lighthouse', 4, '人物/年表.md',
              '守塔人入职七年后遭遇海难。', '守塔人十九岁入职，二十六岁遭遇海难，三十二岁调回内港。')),
          commit('4e253b0', '写入海难当夜的交班记录', '昨天 17:38',
            patch('lighthouse', 3, '人物/海难.md', '',
              '雾里传来三声短笛。他朝海上望了很久，没看见灯。后来那一页交班簿上，始终有三行空白。')),
          commit('c7d1620', '汇总第一卷灯塔出场片段', '昨天 17:35',
            patch('lighthouse', 2, '人物/出场索引.md', '',
`# 守塔人

第三章，邮差在灯塔下等潮水退去。
第六章，守塔人把一张折叠床支在灯室底下。`)),
        ],
      },
    ],
  },
  {
    id: 'portfolio',
    project: '个人站点',
    path: 'D:\\Projects\\portfolio',
    summary: '展示个人设计作品和文章，保留每件作品的详情页与年度文章归档。',
    branches: [
      {
        name: 'fix/mobile-gallery',
        base: '8b631fd',
        changes: [
          patch('portfolio', 5, 'src/gallery/Gallery.css',
`.gallery {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 32px;
}`,
`.gallery {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 32px;
}

@media (max-width: 640px) {
  .gallery {
    grid-template-columns: minmax(0, 1fr);
    gap: 24px;
  }

  .gallery img {
    width: 100%;
    height: auto;
  }
}`),
          patch('portfolio', 3, 'src/gallery/restorePosition.ts',
            'window.scrollTo(0, saved.top)',
`const cover = document.getElementById(saved.id)
if (cover) {
  const top = cover.getBoundingClientRect().top
  window.scrollBy(0, top - saved.offset)
}`),
        ],
        commits: [
          commit('f8c1ba4', '为封面预留原始比例的空间', '14:35',
            patch('portfolio', 4, 'src/gallery/Cover.tsx',
              '<img src={url} alt={title} />',
`<img
  src={url}
  srcSet={variants}
  width={width}
  height={height}
  alt={title}
/>`)),
          commit('c8b06e2', '生成三档作品封面缩图', '14:33',
            patch('portfolio', 7, 'scripts/covers.ts',
              'const widths = [1280]', 'const widths = [480, 800, 1280]')),
        ],
      },
      {
        name: 'feat/archive',
        base: '1c8d471',
        changes: [],
        commits: [
          commit('875cb04', '支持分享指定年份的归档链接', '昨天 16:20',
            patch('archive', 3, 'src/archive/YearLink.tsx',
              '<span>{year}</span>', '<a href={\'#\' + year}>{year}</a>')),
          commit('39ac8be', '在年份旁显示公开文章数', '昨天 16:17',
            patch('archive', 3, 'src/archive/YearGroup.tsx',
              '<h2>{year}</h2>', '<h2 id={year}>{year} <small>{posts.length} 篇</small></h2>')),
        ],
      },
      {
        name: 'main',
        changes: [],
        commits: [
          commit('5b2f71a', '抽查每年首尾两篇文章的链接', '昨天 16:12',
            patch('archive', 4, 'tests/archive.test.ts', '',
`for (const list of Object.values(groups)) {
  await checkArticle(list[0].url)
  await checkArticle(list.at(-1)!.url)
}`)),
          commit('8b631fd', '按年份倒序排列文章', '昨天 16:09',
            patch('archive', 2, 'src/archive/years.ts',
              'const years = Object.keys(groups)',
              'const years = Object.keys(groups).sort().reverse()')),
          commit('1c8d471', '排除尚未发布的草稿', '昨天 16:04',
            patch('archive', 2, 'src/archive/index.ts',
              'const posts = allPosts', 'const posts = allPosts.filter(post => !post.draft)')),
          commit('446b79d', '改用文章发布日期分组', '昨天 16:02',
            patch('archive', 2, 'src/archive/group.ts',
              'const year = post.updatedAt.getFullYear()', 'const year = post.publishedAt.getFullYear()')),
        ],
      },
    ],
  },
  {
    id: 'notes',
    project: '研究笔记',
    path: 'D:\\Notes\\research',
    summary: '整理离线协作与多人编辑的研究资料，按主题维护原文索引和阅读笔记。',
    branches: [
      {
        name: 'notes/offline-collaboration',
        base: '8a2462d',
        changes: [
          patch('sources', 3, '离线协作/综述.md',
`# 离线协作

## 冲突合并

编辑离线修改同一份文档，重连时需要合并两份修改。`,
`# 离线协作

## 冲突合并

一位编辑改了标题，另一位删掉了正文末段。
如果直接采用最后上传的文档，先上传的修改就会丢失。
按段落记录操作可以保留这两处改动。

两人同时改写同一句话时，保留两个版本供作者对读更稳妥。`),
          patch('sources', 2, '离线协作/待归类.md',
            '批注补发归到版本同步。断网恢复草稿归到本地存储。', ''),
        ],
        commits: [
          commit('fe835d7', '补充本地草稿恢复示例', '13:51',
            patch('sources', 3, '离线协作/本地存储.md', '',
              '编辑合上电脑时，最后一段可能尚未发送。把正文快照与待发修改一起写入本地，重启后先恢复草稿，再补发操作。')),
          commit('bb91c54', '梳理断线后的批注补发过程', '13:47',
            patch('sources', 3, '离线协作/版本同步.md', '',
              '一条批注已经送达，回复却没能传回来。重连时先核对批注标识，再传输缺失的回复，避免同一条批注显示两次。')),
        ],
      },
      {
        name: 'main',
        changes: [],
        commits: [
          commit('349f6a0', '标注引文所在章节', '13:44',
            patch('sources', 4, '索引/引文.md',
              '断线重试见版本同步。', '断线重试见《版本同步》第二节，重点对照批注标识和回复顺序。')),
          commit('8a2462d', '合并重复收藏并保留作者原文', '13:41',
            patch('sources', 2, '索引/来源.md',
              '同一篇文章的转载页面单独记一条。', '按作者和标题去重，优先保留作者发布的版本。整理后共十八篇。')),
          commit('b30972d', '拆分离线协作主题索引', '13:39',
            patch('sources', 1, '索引/主题.md',
              '# 离线协作', '# 离线协作\n\n- 冲突合并\n- 版本同步\n- 本地存储')),
          commit('dc345c2', '记录待归类的协作案例', '13:37',
            patch('sources', 2, '离线协作/待归类.md', '',
              '批注补发归到版本同步。断网恢复草稿归到本地存储。')),
        ],
      },
    ],
  },
]

export const repositories = seeds.map(extendEcho)
