import type { Branch, Commit, Patch, Repository } from './repositories'
import type { Run, Worker } from './runs'

function file(run: Run, worker: Worker, path: string, before: string, after: string): Patch {
  return { path, before, after, runId: run.id, workerId: worker.id }
}

// 每组的首个实例负责协调，其余五个分别交付界面、服务和回归用例。
function modules(run: Run) {
  const groups: Worker[][] = []
  for (let i = 1; i < run.workers.length; i += 6) {
    groups.push(run.workers.slice(i, i + 6))
  }
  return groups
}

function plan(run: Run, lead: Worker, children: Worker[]) {
  const lines = children.map(worker => `- ${worker.task}`)
  return file(run, lead, `docs/${run.title}/${lead.task}.md`, '',
    [`# ${lead.task}`, '', lead.instruction, '', ...lines].join('\n'))
}

const historyLog: Record<string, [string, string][]> = {
  search: [['68acfd7', '19:48'], ['0e8bcc9', '19:41'], ['1d0a2f4', '19:32'], ['db51af2', '19:27']],
  transfer: [['c2a893e', '18:36'], ['743bc23', '18:30'], ['ad58bbf', '18:26'], ['901ff7c', '18:11']],
  notify: [['a619b67', '16:19'], ['d5c29d4', '16:08'], ['756df90', '16:01'], ['86dc44b', '15:58']],
  profile: [['7e02bae', '11:54'], ['2a86478', '11:49'], ['c8c1d87', '11:35'], ['46cf60f', '11:27']],
}

function historicalCommits(run: Run): Commit[] {
  const groups = modules(run)
  return groups.map(([lead, ...children], index) => {
    const [hash, time] = historyLog[run.id][index]
    const files = children.map(worker => {
      const path = `docs/${run.title}/${lead.task}/${worker.task}.md`
      const before = `# ${worker.task}\n\n${worker.instruction}`
      const heading = worker.glyph === 'test' ? '回归结果' : '交付记录'
      return file(run, worker, path, before, `${before}\n\n## ${heading}\n\n${worker.action}。`)
    })
    files.unshift(plan(run, lead, children))
    if (index === groups.length - 1) {
      files.unshift(plan(run, run.workers[0], groups.map(group => group[0])))
    }
    return { hash, title: lead.task, time: `昨天 ${time}`, files }
  })
}

// 创建群聊、成员名册、角色权限、入群申请和群公告的实现片段。
// 每组依次对应两对前后端实例，最后一个测试实例单独生成可追溯的用例文档。
type Edit = [path: string, before: string, after: string]

const roomEdits: Edit[][] = [
  [
    ['src/rooms/create/MemberPicker.tsx',
`export function MemberPicker({ contacts }: Props) {
  return (
    <ul className="contacts">
      {contacts.map(person => (
        <li key={person.id}>{person.name}</li>
      ))}
    </ul>
  )
}`,
`export function MemberPicker({ contacts, selection }: Props) {
  return (
    <ul className="contacts">
      {contacts.map(person => (
        <li key={person.id}>
          <button
            type="button"
            aria-pressed={selection.has(person.id)}
            onClick={() => selection.toggle(person.id)}
          >
            <Avatar user={person} />
            {person.name}
          </button>
        </li>
      ))}
    </ul>
  )
}`],
    ['server/rooms/create/members.ts',
      'const members = input.memberIds',
`const members = [...new Set(input.memberIds)]
  .filter(id => id !== ownerId)

if (!members.length) throw new Error('请选择其他成员')
await contacts.assertAvailable(ownerId, members)`],
    ['src/rooms/create/previewName.ts', '',
`export function previewName(title: string, people: Contact[]) {
  if (title.trim()) return title.trim()
  const names = people.slice(0, 3).map(person => person.name)
  return names.join('、') || '新群聊'
}`],
    ['server/rooms/create/requests.sql', '',
`CREATE UNIQUE INDEX rooms_create_once
  ON rooms (owner_id, request_id)
  WHERE request_id IS NOT NULL;`],
  ],
  [
    ['src/rooms/members/MemberList.tsx',
      '<ul>{members.map(renderName)}</ul>',
`<ul aria-label="群成员">
  {members.map(person => (
    <li key={person.id}>
      <Avatar user={person} />
      <span>{person.alias || person.name}</span>
      <RoleLabel role={person.role} />
    </li>
  ))}
</ul>`],
    ['server/rooms/members/order.sql',
      'ORDER BY joined_at',
`ORDER BY
  CASE role
    WHEN 'owner' THEN 0
    WHEN 'admin' THEN 1
    ELSE 2
  END,
  COALESCE(NULLIF(alias, ''), name), user_id`],
    ['src/rooms/members/matches.ts',
      'return member.name.includes(query)',
`const term = query.trim().toLocaleLowerCase()
return [member.alias, member.name].some(name =>
  name?.toLocaleLowerCase().includes(term)
)`],
    ['server/rooms/members/page.ts',
      'return roster.list(roomId)',
`const rows = await roster.list(roomId, { cursor, limit: size + 1 })
const items = rows.slice(0, size)
const next = rows.length > size ? cursorFor(items.at(-1)!) : null
return { items, next }`],
  ],
  [
    ['src/rooms/roles/RoleLabel.tsx', '',
`const labels = { owner: '群主', admin: '管理员' }

export function RoleLabel({ role }: { role: Role }) {
  if (role === 'member') return null
  return <span className="role">{labels[role]}</span>
}`],
    ['server/rooms/roles/remove.ts',
      "return actor.role !== 'member'",
`if (actor.roomId !== target.roomId) return false
if (actor.id === target.id || target.role === 'owner') return false
if (actor.role === 'owner') return true
return actor.role === 'admin' && target.role === 'member'`],
    ['src/rooms/roles/TransferOwner.tsx', '',
`<button
  type="button"
  disabled={!target || target.id === owner.id}
  onClick={() => target && transferTo(target.id)}
>
  转让群主
</button>`],
    ['server/rooms/roles/update.ts',
      'await members.setRole(roomId, userId, role)',
`await rooms.transaction(roomId, async room => {
  room.assertOwner(actorId)
  room.assertNotOwner(userId)
  if (role === 'owner') await room.assignRole(actorId, 'member')
  await room.assignRole(userId, role)
  await room.recordRoleChange(actorId, userId, role)
})`],
  ],
  [
    ['src/rooms/requests/JoinReason.tsx', '',
`<label>
  入群理由
  <textarea
    rows={3}
    value={reason}
    onChange={event => setReason(event.target.value)}
  />
</label>`],
    ['server/rooms/requests/submit.sql',
      'INSERT INTO requests (room_id, user_id) VALUES ($1, $2);',
`INSERT INTO requests (room_id, user_id, reason)
VALUES ($1, $2, $3)
ON CONFLICT (room_id, user_id) WHERE state = 'pending'
DO UPDATE SET reason = EXCLUDED.reason
RETURNING id;`],
    ['src/rooms/requests/QueueLink.tsx',
      '<button onClick={openQueue}>入群申请</button>',
`<button onClick={openQueue}>
  入群申请
  {pending > 0 && <span>{pending}</span>}
</button>`],
    ['server/rooms/requests/approve.sql',
      "UPDATE requests SET state = 'approved' WHERE id = $1;",
`UPDATE requests
SET state = 'approved', reviewer_id = $2
WHERE id = $1 AND state = 'pending'
RETURNING room_id, user_id;`],
  ],
  [
    ['src/rooms/notice/NoticeEditor.tsx',
      '<input value={draft} onChange={updateDraft} />',
`<form onSubmit={publish}>
  <textarea
    aria-label="群公告"
    value={draft}
    onChange={updateDraft}
    rows={5}
  />
  <button disabled={!draft.trim()}>发布公告</button>
</form>`],
    ['server/rooms/notice/publish.ts',
      'return notices.publish(roomId, text)',
`const actor = await members.get(roomId, actorId)
if (!actor || actor.role === 'member') {
  throw new Error('仅群主和管理员可以发布公告')
}
return notices.publish(roomId, text.trim())`],
    ['src/rooms/notice/Notice.css', '',
`.notice[data-read="true"] .body {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notice[data-expanded="true"] .body {
  white-space: pre-wrap;
}`],
    ['server/rooms/notice/read.sql', '',
`INSERT INTO notice_reads (room_id, user_id, revision)
VALUES ($1, $2, $3)
ON CONFLICT (room_id, user_id) DO UPDATE
SET revision = GREATEST(notice_reads.revision, EXCLUDED.revision);`],
  ],
]

const roomLog = [
  ['a47c5d8', '建立群聊与成员管理需求索引', '14:12'],
  ['b6a91c2', '拆分建群流程与重复提交检查', '14:15'],
  ['cf207a6', '约定成员名册的排序和翻页规则', '14:19'],
  ['934e18c', '明确群主和管理员的操作范围', '14:23'],
  ['7b6f1e4', '梳理入群申请的并行审批流程', '14:26'],
  ['9ce8b21', '记录公告更新后的阅读规则', '14:29'],
]

function roomBranch(room: Run): Branch {
  const groups = modules(room)
  const plans = [
    plan(room, room.workers[0], groups.map(group => group[0])),
    ...groups.map(([lead, ...children]) => plan(room, lead, children)),
  ]
  const commits = roomLog.map(([hash, title, time], i) => ({
    hash, title, time, files: [plans[i]],
  })).reverse()
  const changes = groups.flatMap((group, i) => {
    const edits = roomEdits[i].map(([path, before, after], j) =>
      file(room, group[j + 1], path, before, after))
    const test = group[5]
    const setup = `# ${test.task}\n\n${test.instruction}`
    const status = { done: '已完成', waiting: '等待执行', running: '复测中' }[test.state]
    edits.push(file(room, test, `tests/rooms/${test.task}.md`, '',
      `${setup}\n\n## ${status}\n\n${test.action}。`))
    return edits
  })
  return { name: 'feat/group-chat', base: 'f30c7a8', commits, changes }
}

export function appendHistory(repo: Repository, runs: Run[]): Repository {
  if (repo.id !== 'echo' || repo.branches.some(branch => branch.name === 'feat/group-chat')) return repo
  const [room, ...history] = runs
  const branches = repo.branches.flatMap(branch => branch.name === 'main'
    ? [roomBranch(room), { ...branch, commits: [...branch.commits, ...history.flatMap(historicalCommits)] }]
    : [branch])
  return { ...repo, branches }
}
