import { isForChat } from '../forchat/mode'

// Only the standalone sample has locally persisted edits to recover.
// Local storage carries the shared save. A conflicting edit stays in a separate
// record referenced by this window, never mixed with another draft's file IDs.
const prefix='workbench.v1.'
const backupKey=prefix+'edit-conflict.'
const temporaryKey=prefix+'edit-temporary.'
const pointer=prefix+'edit-pointers'
const references=prefix+'edit-refs.'
type Values=Record<string,string>
type Field={name:string;initial:string;raw:()=>string;apply:(raw:string)=>void}
type Failure='quota'|'readonly'
export type Conflict={id:string;title:string;local:Values;other:Values;durable:boolean;copy?:string;saved?:number;
  unsaved?:boolean;clearing?:boolean;temporary?:boolean;failure?:Failure}
type Copy={id:string;local:Values;owner?:string;saved?:number;failure?:Failure}
interface Group {
  id:string
  fields:Map<string,Field>
  known:Values
  edited:boolean
  pending?:Conflict
}
const groups=new Map<string,Group>()
const listeners=new Set<()=>void>()
const pointers:Record<string,string>=Object.create(null)
const recoverable=new Map<string,Copy>()
const owner=crypto.randomUUID()
const locks=new Map<string,()=>void>()
const waiting=new Set<string>()
let rows:Conflict[]=[]
let active=''
const changed=()=>{
  rows=[...groups.values()].flatMap(group=>group.pending?[group.pending]:[])
  rows.sort((a,b)=>Number(a.durable)-Number(b.durable))
  for(const [copy,saved] of recoverable) {
    const group=groups.get(saved.id)
    if(!group||group.pending||!compatible(group,saved))continue
    rows.push({copy,id:group.id,title:title(group.id),saved:saved.saved,local:saved.local,other:record(group,false),durable:true,failure:saved.failure})
  }
  for(const fn of listeners)fn()
}
export function subscribeConflicts(listener:()=>void) {
  listeners.add(listener)
  return ()=>{listeners.delete(listener)}
}
export const readConflicts=()=>rows
export const readActive=()=>active

function keyFor(name:string) {
  if(name.startsWith('attachments.'))return 'draft.'+name.slice(12)
  if(name.startsWith('desk.outline.'))return name.endsWith('.kind')?'':name.replace(/\.draft$/,'')
  return /^(draft\.|desk\.notes\.|layouts\.|review-drafts\.|proposal\.|worker\.draft\.)/.test(name)?name:''
}

function title(id:string) {
  if(id.startsWith('draft.'))return '会话草稿'
  if(id.startsWith('desk.notes.'))return '项目随手记'
  if(id.startsWith('desk.outline.'))return '创作大纲'
  if(id.startsWith('layouts.'))return '工作台布局'
  if(id.startsWith('proposal.'))return '需求提议'
  if(id.startsWith('worker.draft.'))return 'Worker 草稿'
  return '验收意见'
}
function record(group:Group,external:boolean) {
  const result:Values={}
  for(const field of group.fields.values())
    result[field.name]=external?localStorage.getItem(prefix+field.name)??field.initial:field.raw()
  return result
}
function equal(a:Values,b:Values) {
  return Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>a[k]===b[k])
}
function nonempty(group:Group,values:Values) {
  if(group.id.startsWith('draft.')) {
    const draft=JSON.parse(values[group.id]??'{}')
    const attachments=values['attachments.'+group.id.slice(6)]
    return !!(draft?.text||draft?.reference||draft?.parentId||draft?.revise||(attachments&&attachments!=='[]'))
  }
  if(group.id.startsWith('desk.notes.'))return values[group.id]!=='""'
  if(group.id.startsWith('worker.draft.'))return values[group.id]!=='null'
  if(group.id.startsWith('review-drafts.')){
    const value=JSON.parse(values[group.id]??'null')
    if(!value)return false
    const notes=typeof value.text==='string'?[value]:Object.values(value)
    return notes.some(note=>!!(note?.text||note?.field||note?.excerpt||note?.fileId))
  }
  return true
}

function clearCopy(group:Group) {
  clearTemporary(group)
  const id=pointers[group.id]
  if(id) {
    delete pointers[group.id]
    try {sessionStorage.setItem(pointer,JSON.stringify(pointers))}catch { /* Retire the local copy independently. */ }
    try {localStorage.removeItem(backupKey+id)}catch { /* Never delete the canonical save on cleanup failure. */ }
    release(id)
  }
  group.pending=undefined
  if(active===group.id)active=''
}
function failure(error:unknown):Failure {
  return error instanceof DOMException&&error.name==='QuotaExceededError'?'quota':'readonly'
}
function clearTemporary(group:Group){
  if(!group.pending?.temporary)return
  try{sessionStorage.removeItem(temporaryKey+group.id)}catch{/* Clearing a temporary save cannot affect the shared version. */}
}
function keepTemporary(group:Group,row:Conflict){
  // Session storage survives a refresh when this origin's shared quota is full.
  // File entries contain only references. IndexedDB remains the only blob store.
  try{
    sessionStorage.setItem(temporaryKey+group.id,JSON.stringify(row))
    row.temporary=true
  }catch {clearTemporary(group)}
  group.pending=row
  group.edited=true
  changed()
}
function unsaved(group:Group,local:Values,reason:Failure){
  const clearing=!nonempty(group,local)&&nonempty(group,group.known)
  keepTemporary(group,{id:group.id,title:title(group.id),local,other:group.known,durable:false,
    unsaved:true,clearing,failure:reason})
}
function backup(group:Group,local:Values,other:Values,reason?:Failure) {
  let durable=false
  try {
    const key=pointers[group.id]??crypto.randomUUID()
    if(!pointers[group.id])hold(key,()=>pointers[group.id]===key)
    if(!group.pending?.durable||!equal(group.pending.local,local))
      localStorage.setItem(backupKey+key,JSON.stringify({id:group.id,local,owner,saved:Date.now()}))
    if(!pointers[group.id]) {
      pointers[group.id]=key
      try {sessionStorage.setItem(pointer,JSON.stringify(pointers))}catch { /* Available via recovery. */ }
    }
    durable=true
  }catch(error) {reason=failure(error)}
  group.known=other
  const row={id:group.id,title:title(group.id),local,other,durable,failure:reason}
  if(!durable)return keepTemporary(group,row)
  clearTemporary(group)
  group.pending=row
  changed()
}
function replace(group:Group,values:Values) {
  group.known=values
  group.edited=false
  for(const field of group.fields.values())field.apply(values[field.name]??field.initial)
  fileReferences()
  if(recoverable.size)changed()
}
function readRemote(group:Group) {
  try {return record(group,true)}
  catch {return group.known}
}
function check(group:Group,intent=false) {
  let latest:Values
  try{latest=record(group,true)}catch(error){
    if(intent&&!group.pending)unsaved(group,record(group,false),failure(error))
    return
  }
  if(equal(latest,group.known))return
  const local=record(group,false)
  if(equal(latest,local)) {
    group.known=latest
    if(group.pending) {clearCopy(group);changed()}
  } else if(group.edited||intent||group.pending)backup(group,local,latest)
  else replace(group,latest)
}

// Save only changed fields. If one half of a draft and its attachment list
// fails, undo the writes that still contain our exact value before retrying.
function writeChanges(group:Group,local:Values,latest:Values){
  const updates=[...group.fields.keys()].filter(k=>latest[k]!==local[k])
  const written=new Map<string,string|null>()
  try{
    for(const name of updates){
      const value=localStorage.getItem(prefix+name)
      if((value??group.fields.get(name)!.initial)!==latest[name])throw new Error('Changed during save')
      localStorage.setItem(prefix+name,local[name])
      written.set(name,value)
    }
  }catch(error){
    for(const [name,value] of written){
      try{
        if(localStorage.getItem(prefix+name)!==local[name])continue
        if(value===null)localStorage.removeItem(prefix+name)
        else localStorage.setItem(prefix+name,value)
      }catch{/* The next read will identify a partial write as a conflict. */}
    }
    throw error
  }
}
function saveVersion(group:Group,local:Values){
  try{
    const latest=record(group,true)
    if(!equal(group.known,latest)&&!equal(local,latest))return backup(group,local,latest)
    writeChanges(group,local,latest)
  }catch(error){
    const latest=readRemote(group)
    if(!equal(group.known,latest))return backup(group,local,latest)
    return unsaved(group,local,failure(error))
  }
  const dirty=!!group.pending
  if(dirty)clearCopy(group)
  group.known=local
  group.edited=nonempty(group,local)
  if(dirty||recoverable.size)changed()
}
export function retrySave(row:Conflict){
  const group=groups.get(row.id)
  if(!group||group.pending!==row)return
  if(row.unsaved)saveVersion(group,row.local)
  else backup(group,row.local,readRemote(group))
  if(group.pending&&active!==row.id)revealConflict(row.id)
  fileReferences()
}

function readCopy(key:string) {
  try {
    const saved=JSON.parse(localStorage.getItem(backupKey+key)??'null')
    if(!saved?.local||typeof saved.id!=='string'||!keyFor(saved.id))return
    for(const [name,value] of Object.entries(saved.local)){
      if(keyFor(name)!==saved.id||typeof value!=='string')return
      JSON.parse(value)
    }
    return saved as Copy
  } catch { /* Preserve current inputs when a backup is unreadable. */ }
}
function compatible(group:Group,saved:Copy) {
  return group.fields.size===Object.keys(saved.local).length&&[...group.fields.keys()].every(k=>k in saved.local)
}

// Web Locks are released by the browser when the document closes, including
// unexpected exits. Other windows wait passively instead of polling storage.
function release(key:string) {
  locks.get(key)?.()
  locks.delete(key)
}
function hold(key:string,claim:()=>boolean) {
  if(!navigator.locks){queueMicrotask(()=>{try{claim()}catch{/* Read-only window. */}});return}
  void navigator.locks.request(backupKey+key,{ifAvailable:true},lock=>{
    if(!lock){
      if(recoverable.delete(key))changed()
      observe(key)
      return
    }
    if(claim())return new Promise<void>(resolve=>locks.set(key,resolve))
  }).catch(()=>{/* An unavailable lock must never authorize replacing another window. */})
}
function observe(key:string) {
  if(waiting.has(key)||locks.has(key)||Object.values(pointers).includes(key))return
  const show=()=>{
    waiting.delete(key)
    const saved=readCopy(key)
    if(!saved||(!navigator.locks&&saved.owner))return
    recoverable.set(key,saved)
    changed()
  }
  if(!navigator.locks){show();return}
  waiting.add(key)
  void navigator.locks.request(backupKey+key,{mode:'shared'},show).catch(()=>waiting.delete(key))
}
function reclaim(key:string,id:string,row?:Conflict,useSaved=true) {
  hold(key,()=>{
    const saved=readCopy(key)
    const group=groups.get(id)
    if(!saved||saved.id!==id||pointers[id]||group?.pending&&!group.pending.temporary)return false
    if(!navigator.locks&&saved.owner&&saved.owner!==owner)return false
    function unavailable(error:unknown) {
      if(saved)recoverable.set(key,{...saved,failure:failure(error)})
      changed()
      return false
    }
    if(row){
      if(!group||!compatible(group,saved)||!equal(row.local,saved.local)||
        !equal(row.other,record(group,false))||!equal(row.other,readRemote(group))){
        if(group)check(group)
        return false
      }
      if(!useSaved){
        try{localStorage.removeItem(backupKey+key)}catch(error){return unavailable(error)}
        recoverable.delete(key)
        active=''
        changed()
        return false
      }
    }else if(group?.edited&&!group.pending?.temporary){
      recoverable.set(key,saved)
      changed()
      return false
    }
    try{localStorage.setItem(backupKey+key,JSON.stringify({...saved,owner}))}
    catch(error){return unavailable(error)}
    pointers[id]=key
    try {sessionStorage.setItem(pointer,JSON.stringify(pointers))}catch { /* Keep the durable local copy. */ }
    recoverable.delete(key)
    if(group)restoreFields(group,saved)
    if(row)active=id
    changed()
    return true
  })
}
function restoreFields(group:Group,saved:Copy) {
  if(group.pending?.temporary||!compatible(group,saved))return
  const local=saved.local
  group.edited=true
  group.pending={id:group.id,title:title(group.id),local,other:group.known,durable:true}
  for(const field of group.fields.values())field.apply(local[field.name])
  queueMicrotask(()=>{fileReferences();changed()})
}

function restoreTemporary(group:Group) {
  try{
    const name=temporaryKey+group.id
    const row=JSON.parse(sessionStorage.getItem(name)??'null') as Conflict|null
    if(!row||row.id!==group.id||!compatible(group,row))return false
    for(const raw of Object.values(row.local))JSON.parse(raw)
    if(equal(row.local,group.known)){
      sessionStorage.removeItem(name)
      return false
    }
    group.edited=true
    group.pending={...row,title:title(group.id),temporary:true,durable:false,
      unsaved:row.unsaved&&equal(row.other,group.known),other:group.known}
    for(const field of group.fields.values())field.apply(row.local[field.name])
    queueMicrotask(()=>{fileReferences();changed()})
    return true
  }catch{return false}
}

export function watchField(field:Field) {
  const id=keyFor(field.name)
  if(!id)return
  let group=groups.get(id)
  if(!group){
    group={id,fields:new Map(),known:{},edited:false}
    groups.set(id,group)
  }
  group.fields.set(field.name,field)
  group.known[field.name]=field.raw()
  const saved=pointers[id]&&readCopy(pointers[id])
  if(!restoreTemporary(group)&&saved)restoreFields(group,saved)
  if(recoverable.size)queueMicrotask(changed)
  if(field.name.startsWith('attachments.'))queueMicrotask(fileReferences)
  return ()=>{
    // Compare with storage before every write, including writes that beat
    // delivery of the asynchronous storage event from the other window.
    const local=record(group,false)
    if(!group.pending||group.pending.unsaved)saveVersion(group,local)
    else {
      const latest=readRemote(group)
      if(equal(local,latest)) {
        clearCopy(group)
        group.known=latest
        group.edited=false
        changed()
      } else backup(group,local,latest)
    }
    if(field.name.startsWith('attachments.'))fileReferences()
  }
}

export function hasPendingConflict(name:string) {
  const group=groups.get(keyFor(name))
  if(!group)return false
  check(group,true)
  return !!group.pending
}
export function revealConflict(name:string) {
  active=name
  changed()
}
export function chooseCopy(conflict:Conflict,local:boolean) {
  if(conflict.copy)return reclaim(conflict.copy,conflict.id,conflict,local)
  const group=groups.get(conflict.id)
  if(!group?.pending||group.pending.unsaved)return
  let latest:Values
  try{latest=record(group,true)}catch(error){
    backup(group,conflict.local,group.known,failure(error))
    return
  }
  if(!equal(conflict.other,latest)||group.pending!==conflict) {
    check(group)
    return
  }
  if(local) {
    try {
      writeChanges(group,conflict.local,latest)
    } catch(error) {
      backup(group,conflict.local,readRemote(group),failure(error))
      return
    }
  }
  const chosen=local?conflict.local:latest
  clearCopy(group)
  replace(group,chosen)
  changed()
}

let refKey=''
function fileReferences() {
  if(!refKey)return
  try {
    const refs:string[]=[]
    for(const g of groups.values())for(const field of g.fields.values())if(field.name.startsWith('attachments.')) {
      for(const f of JSON.parse(field.raw()))if(f?.id)refs.push(f.id)
    }
    const value=refs.length?JSON.stringify(refs):null
    if(localStorage.getItem(refKey)===value)return
    if(value)localStorage.setItem(refKey,value)
    else localStorage.removeItem(refKey)
  }catch { /* Unavailable storage is handled as in-use by the removal guard. */ }
}

export function isAttachmentInUse(id:string) {
  try {
    return Object.keys(localStorage).some(key=>
      [prefix+'feedback',prefix+'attachments.',backupKey,references].some(k=>key.startsWith(k))&&
      localStorage.getItem(key)?.includes(id))
  } catch { return true }
}

if(typeof window!=='undefined'&&!__FORCHAT_HOST__&&!isForChat()) {
  try {
    const prior=JSON.parse(sessionStorage.getItem(pointer)??'{}') as Record<string,string>
    for(const [id,key] of Object.entries(prior))reclaim(key,id)
    for(const key of Object.keys(localStorage))if(key.startsWith(backupKey)){
      const id=key.slice(backupKey.length)
      if(!Object.values(prior).includes(id))observe(id)
    }
  }catch { /* New window. */ }
  refKey=references+crypto.randomUUID()
  window.addEventListener('storage',event=>{
    if(event.key===null){for(const group of groups.values())check(group);return}
    if(!event.key.startsWith(prefix))return
    if(event.key.startsWith(backupKey)){
      const key=event.key.slice(backupKey.length)
      if(recoverable.delete(key))changed()
      if(event.newValue)observe(key)
      return
    }
    const group=groups.get(keyFor(event.key.slice(prefix.length)))
    if(group)check(group)
  })
  window.addEventListener('pagehide',event=>{
    try{
      localStorage.removeItem(refKey)
      if(!event.persisted&&!navigator.locks)for(const key of Object.values(pointers)){
        const saved=readCopy(key)
        if(saved?.owner===owner)localStorage.setItem(backupKey+key,JSON.stringify({...saved,owner:''}))
      }
    }catch { /* Read-only. */ }
  })
  window.addEventListener('pageshow',()=>{for(const group of groups.values())check(group);fileReferences()})
}
