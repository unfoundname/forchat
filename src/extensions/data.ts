import type { GlyphName } from '../shared/Glyph'

export interface Plugin {
  id: string
  name: string
  description: string
  glyph: GlyphName
  events: string[]
  sample: string
  enabled: boolean
  permission: string
}

export interface Rule {
  id: string
  name: string
  plugin: string
  event: string
  flow: string
  project: string
  keyword: string
  archive: boolean
  enabled: boolean
}

export const plugins: Plugin[] = [
  {
    id: 'browser', name: '浏览器采集', glyph: 'browser', enabled: true,
    description: '把浏览器中选取的段落或整篇文章送到工作台，保留网页标题和出处。',
    events: ['网页选段', '收藏文章'],
    sample: '移动端作品集加载图片前，可以按照原图宽高提前留出空间。从详情返回时，先找到上次浏览的作品，再恢复它到屏幕上沿的距离。',
    permission: '仅读取主动发送的网页内容、标题和地址',
  },
  {
    id: 'files', name: '文件夹监听', glyph: 'archive', enabled: true,
    description: '关注指定目录里的文件变化，等文件写入完成后再把内容交给工作流。',
    events: ['新增文件', '文件更新'],
    sample: '人物素材目录新增《老渡船司机.md》。他记得那晚雾来得早，自己亲手解开了末班船的缆绳，却没见邮差上船。',
    permission: '读取所选文件夹内的文件名和内容',
  },
  {
    id: 'git', name: 'Git 仓库', glyph: 'branch', enabled: true,
    description: '接收项目的提交与合并记录，附上分支名称和变更文件清单。',
    events: ['新增提交', '分支合并'],
    sample: 'fix/unread-count 新增提交「保留两端较新的已读位置」，修改了 server/messages/mergePosition.ts。',
    permission: '读取已关联仓库的分支、提交和文件差异',
  },
  {
    id: 'pet', name: '外部桌宠', glyph: 'chip', enabled: true,
    description: '接收桌宠应用转交的灵感和口述任务，把对话里想到的细节送到项目。',
    events: ['记录灵感', '转交任务'],
    sample: '雾港来信里，守塔人每晚都削好一支铅笔。可以让分拣员通过交班簿上突然变粗的笔迹，发现那晚还有另一个人值过班。',
    permission: '仅接收外部桌宠主动转交的文字',
  },
  {
    id: 'issues', name: '问题跟踪', glyph: 'review', enabled: true,
    description: '将新建或重新打开的问题连同复现步骤交给项目负责人。',
    events: ['新建问题', '重新打开问题'],
    sample: '语音通话中切换耳机后，通话栏依然显示静音，另一端却能听到声音。切回原设备后恢复正常。',
    permission: '读取已关联项目的问题描述、标签和状态',
  },
  {
    id: 'notes', name: '笔记同步', glyph: 'book', enabled: false,
    description: '从指定笔记本接收新增摘录，保留原有标题、正文和主题标签。',
    events: ['新增摘录', '更新笔记'],
    sample: '离线协作笔记新增一条摘录。重新连接时，先比对双方已有的批注标识，再补传缺失的批注和回复。',
    permission: '读取所选笔记本的标题、正文和标签',
  },
]

export const rules: Rule[] = [
  {
    id: 'collect', name: '整理网页摘录', plugin: 'browser', event: '网页选段',
    flow: 'literature', project: '研究笔记', keyword: '', archive: true, enabled: true,
  },
  {
    id: 'mobile', name: '将移动端设计参考用于作品集', plugin: 'browser', event: '网页选段',
    flow: 'optimize', project: '个人站点', keyword: '移动端', archive: false, enabled: true,
  },
  {
    id: 'cast', name: '从人物素材补全小传', plugin: 'files', event: '新增文件',
    flow: 'character', project: '雾港来信', keyword: '人物素材', archive: true, enabled: true,
  },
  {
    id: 'sync-check', name: '复查未读消息同步', plugin: 'git', event: '新增提交',
    flow: 'messages', project: '回声通讯', keyword: 'fix/unread-count', archive: false, enabled: true,
  },
  {
    id: 'inspiration', name: '把桌宠记录的灵感补进大纲', plugin: 'pet', event: '记录灵感',
    flow: 'novel', project: '雾港来信', keyword: '雾港来信', archive: true, enabled: true,
  },
  {
    id: 'voice-fix', name: '复现语音通话问题', plugin: 'issues', event: '新建问题',
    flow: 'fix', project: '回声通讯', keyword: '语音通话', archive: false, enabled: false,
  },
]
