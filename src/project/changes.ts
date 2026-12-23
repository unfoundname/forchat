import { repositories, type Patch, type Repository } from '../data/repositories'

export type ProjectView = {
  id: string
  branch?: string
  pane?: 'changes' | 'commits'
  commit?: string
  file?: string
  section?: 'sessions' | 'requirements' | 'artifacts' | 'files' | 'git' | 'desk'
  need?:string
  compare?:string
}

export const repositoryFor = (name: string, sources = repositories) => sources.find(repo => repo.project === name)!
export const fileName = (path: string) => path.split('/').at(-1)!
export const directory = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf('/')))
export const fileStatus = (file: Patch) => !file.before ? '新增' : !file.after ? '删除' : '修改'

const emptyBranch:Repository['branches'][number] = { name:'', changes:[], commits:[] }
export function projectState(view: ProjectView, repo:Repository) {
  const branch = repo.branches.find(item => item.name === view.branch) ?? repo.branches[0] ?? emptyBranch
  const commit = branch.commits.find(item => item.hash === view.commit)
  const pane = commit ? 'commits' : view.pane ?? (branch.changes.length ? 'changes' : 'commits')
  const files = commit ? commit.files : pane === 'changes' ? branch.changes : []
  const file = files.find(item => item.path === view.file)
  return { repo, branch, commit, files, file, pane }
}

export function projectHash(view: ProjectView) {
  const {id, ...options} = view
  const query = new URLSearchParams()
  for (const [key,value] of Object.entries(options)) if (value) query.set(key,value)
  return '#project/' + id + (query.size ? '?' + query : '')
}

export function parseProject(hash: string, sources = repositories): ProjectView | undefined {
  const [path, search] = hash.split('?')
  const repo = sources.find(r => '#project/' + r.id === path)
  if (!repo) return
  const q = new URLSearchParams(search)
  const branch = repo.branches.find(b => b.name === q.get('branch'))
  const pane = q.get('pane')
  const section = q.get('section')
  return {
    id:repo.id, branch:branch?.name, pane:pane === 'changes' || pane === 'commits' ? pane : undefined,
    commit:q.get('commit') ?? undefined, file:q.get('file') ?? undefined,
    section:section === 'desk' || section === 'git' || section === 'sessions' || section === 'requirements' || section === 'artifacts' || section === 'files'
      ? section : branch || pane ? 'git' : undefined,
    need:q.get('need') ?? undefined,
    compare:section==='artifacts'&&q.has('compare')?q.get('compare')??undefined:undefined,
  }
}

export type Difference = {
  kind: 'same' | 'add' | 'remove'
  text: string
  oldNumber?: number
  newNumber?: number
}

const lines = (text: string) => text ? text.replace(/\r?\n$/, '').split(/\r?\n/) : []

// These are small local sample files. Compute the edit script once per immutable patch.
const cache = new WeakMap<Patch, ReturnType<typeof compare>>()
function compare(file: Patch) {
  const a = lines(file.before)
  const b = lines(file.after)
  const common = Array.from({length:a.length+1}, () => new Uint32Array(b.length+1))
  for (let i=a.length-1; i>=0; i--) {
    for (let j=b.length-1; j>=0; j--) {
      common[i][j] = a[i] === b[j] ? 1+common[i+1][j+1] : Math.max(common[i+1][j], common[i][j+1])
    }
  }
  const rows: Difference[] = []
  let i=0, j=0, added=0, removed=0
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      rows.push({kind:'same', text:a[i], oldNumber:++i, newNumber:++j})
    } else if (i < a.length && (j === b.length || common[i+1][j] >= common[i][j+1])) {
      rows.push({kind:'remove', text:a[i], oldNumber:++i})
      removed++
    } else {
      rows.push({kind:'add', text:b[j], newNumber:++j})
      added++
    }
  }
  return { rows, added, removed }
}
export function compareFile(file: Patch) {
  if (!cache.has(file)) cache.set(file, compare(file))
  return cache.get(file)!
}

export function totals(files: Patch[]) {
  return files.reduce((sum,file) => {
    const {added,removed} = compareFile(file)
    return { added:sum.added+added, removed:sum.removed+removed }
  }, {added:0, removed:0})
}

export type Review = { patch: Patch; branch: string; commit?: string }
export function cite(review: Review) {
  return (review.commit ?? review.branch) + ' / ' + review.patch.path
}

