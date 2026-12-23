import {fileBlob, fileKind, type FileItem} from './files'

// ForChat's session_attachments.py accepts these three wire formats. Keep the
// mapped payload ephemeral: the conversation store only needs FileItem ids.
const images = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'] as const
type ImageType = typeof images[number]
type Media =
  | {kind:'image'; media_type:ImageType}
  | {kind:'audio'; media_type:'audio/webm'}
export type HandoffAttachment =
  | {kind:'text'; name:string; text:string}
  | (Media & {name:string; data:string})

const textLimit = 2_000_000
const mediaLimit = 10 * 1024 * 1024
const pixelLimit = 40_000_000

function format(file:FileItem):Media | {kind:'text'} | undefined {
  if (file.origin !== 'user') return
  const type = (file.media_type || file.mime || '').split(';')[0].trim().toLowerCase()
  const kind = fileKind(file)
  if (kind === 'audio' && type === 'audio/webm') return {kind:'audio',media_type:type}
  const image = images.find(value=>value === type)
  if (kind === 'image' && image) return {kind:'image',media_type:image}
  if (kind === 'text' && !/^(image|audio|video)\//.test(type) && type !== 'application/pdf') return {kind}
}

/** Classification for display only. No reads from disk until explicit submission. */
export function supportsHandoff(file:FileItem) {
  return format(file) !== undefined
}

function characterCount(value:string) {
  // Python len() counts astral characters once, unlike JS string.length.
  let count = 0
  for (const _ of value) count++
  return count
}

function checkSize(kind:'image'|'audio'|'text',bytes:number) {
  if (kind === 'text') {
    if (bytes > 4 * textLimit + 3) throw new Error('一条消息的文本附件总长度不能超过 200 万字符')
  } else if (bytes > mediaLimit) {
    throw new Error('单个' + (kind === 'audio' ? '录音' : '图片') + '附件不能超过 10 MiB')
  }
}

async function readText(blob:Blob) {
  const bytes = new Uint8Array(await blob.arrayBuffer())
  const encoding = bytes[0] === 255 && bytes[1] === 254 ? 'utf-16le' :
    bytes[0] === 254 && bytes[1] === 255 ? 'utf-16be' : 'utf-8'
  let text:string
  try {
    text = new TextDecoder(encoding,{fatal:true}).decode(bytes)
  } catch {
    throw new Error('无法读取文本附件，请使用 UTF-8 或带字节序标记的 UTF-16 编码')
  }
  if (!text.trim()) throw new Error('文本附件为空')
  return text
}

function matches(bytes:Uint8Array, offset:number, expected:string) {
  for (let i=0; i<expected.length; i++) {
    if (bytes[offset+i] !== expected.charCodeAt(i)) return false
  }
  return true
}

function checkPixels(width:number,height:number) {
  if (width*height > pixelLimit) throw new Error('图片像素过多，不能超过 4000 万像素')
  if (!width || !height) throw new Error('图片尺寸无效')
}

// Read declared dimensions before full decoding so huge rasters are rejected cheaply.
async function checkImage(blob:Blob, mime:ImageType) {
  const invalid = new Error('图片内容与类型不匹配或文件已损坏')
  const bytes = new Uint8Array(await blob.arrayBuffer())
  const view = new DataView(bytes.buffer)
  if (bytes.length < 24) throw invalid
  if (mime === 'image/png') {
    if (!matches(bytes,0,'\x89PNG\r\n\x1a\n') || !matches(bytes,12,'IHDR')) throw invalid
    checkPixels(view.getUint32(16),view.getUint32(20))
  } else if (mime === 'image/gif') {
    if (!matches(bytes,0,'GIF87a') && !matches(bytes,0,'GIF89a')) throw invalid
    checkPixels(view.getUint16(6,true),view.getUint16(8,true))
  } else if (mime === 'image/webp') {
    if (!matches(bytes,0,'RIFF') || !matches(bytes,8,'WEBP') || bytes.length < 30) throw invalid
    if (matches(bytes,12,'VP8X')) {
      const uint24 = (n:number) => bytes[n]+256*bytes[n+1]+65536*bytes[n+2]
      checkPixels(1+uint24(24),1+uint24(27))
    } else if (matches(bytes,12,'VP8L')) {
      const dimensions = view.getUint32(21,true)
      checkPixels(1+(dimensions & 16383),1+((dimensions>>>14)&16383))
    } else if (matches(bytes,12,'VP8 ')) {
      checkPixels(view.getUint16(26,true)&16383,view.getUint16(28,true)&16383)
    } else throw invalid
  } else {
    if (!matches(bytes,0,'\xff\xd8\xff')) throw invalid
    let found = false
    for (let i=2; i+8 < bytes.length;) {
      if (bytes[i++] !== 255) break
      while (bytes[i] === 255) i++
      if (i+8 > bytes.length) break
      const marker = bytes[i++]
      if (marker === 0xda || marker === 0xd9) break
      if (marker >= 0xc0 && marker <= 0xcf && ![0xc4,0xc8,0xcc].includes(marker)) {
        checkPixels(view.getUint16(i+5),view.getUint16(i+3))
        found = true
        break
      }
      const length = view.getUint16(i)
      if (length < 2) break
      i += length
    }
    if (!found) throw invalid
  }
  try {
    const bitmap = await createImageBitmap(blob)
    try { checkPixels(bitmap.width,bitmap.height) } finally { bitmap.close() }
  } catch (error) {
    if (error instanceof DOMException) throw invalid
    throw error
  }
}

// Match ForChat's WebM envelope: one Opus track, at least one valid block,
// including unknown-sized streaming clusters emitted by MediaRecorder.
function checkRecording(bytes:Uint8Array) {
  const invalid = new Error('录音不是完整的 WebM/Opus 音频')
  const header = 0x1a45dfa3, segment = 0x18538067, tracks = 0x1654ae6b, cluster = 0x1f43b675
  const siblings = [tracks,cluster,0x114d9b74,0x1549a966,0x1c53bb6b,0x1941a469,0x1043a770,0x1254c367]
  let elements = 0
  function integer(start:number, end:number) {
    let n = 0n
    for (let i=start; i<end; i++) n = (n << 8n) + BigInt(bytes[i])
    return n
  }
  function vint(at:number, limit:number, tag=false) {
    if (!bytes[at]) throw invalid
    const width = Math.clz32(bytes[at]) - 23
    const end = at + width
    if (end > limit || (tag && width>4)) throw invalid
    const marker = 1n << BigInt(7 * width)
    const raw = integer(at,end)
    const value = tag ? raw : raw ^ marker
    return {value,end,open:value===marker-1n}
  }
  type Element = {id:number; from:number; to:number; open:boolean}
  function read(at:number,limit:number):Element {
    if (++elements > 250000) throw invalid
    const tag = vint(at,limit,true)
    const size = vint(tag.end,limit)
    const to = size.open ? limit : size.end+Number(size.value)
    if (to>limit) throw invalid
    return {id:Number(tag.value),from:size.end,to,open:size.open}
  }
  function* children(parent:Element) {
    for (let at=parent.from; at<parent.to;) {
      const child = read(at,parent.to)
      if (child.open) throw invalid
      yield child
      at = child.to
    }
  }
  function audioTrack(node:Element) {
    let number = 0n
    for (const entry of children(node)) {
      if (entry.id!==0xae) continue
      if (number || entry.to-entry.from>65536) throw invalid
      const fields = new Map<number,Uint8Array>()
      for (const field of children(entry)) {
        if (field.id===0xe0) throw invalid
        if (![0xd7,0x83,0x86,0x63a2,0xe1].includes(field.id)) continue
        if (fields.has(field.id)) throw invalid
        fields.set(field.id, bytes.subarray(field.from,field.to))
        if (field.id===0xd7) {
          if (field.to-field.from>8) throw invalid
          number = integer(field.from,field.to)
        }
      }
      const codec = fields.get(0x86), config = fields.get(0x63a2), type = fields.get(0x83)
      if (!number || type?.length!==1 || type[0]!==2 || codec?.length!==6 || !matches(codec,0,'A_OPUS')
        || !fields.get(0xe1)?.length || !config || config.length<19 || !matches(config,0,'OpusHead')
        || config[8]!==1 || !config[9]) throw invalid
    }
    if (!number) throw invalid
    return number
  }
  let track = 0n, recorded = false
  function block(node:Element) {
    const index = vint(node.from,node.to)
    if (index.value!==track || index.end+4>=node.to || (bytes[index.end+2]&6)) throw invalid
    const packet = bytes.subarray(index.end+3,node.to)
    const code = packet[0]&3
    const length = packet.length-1
    if (code===0 && length>1275) throw invalid
    if (code===1 && (length>2550 || length%2)) throw invalid
    if (code===2) {
      const wide = packet[1]>=252
      const remaining = length - (wide?2:1) - packet[1] - (wide ? 4*packet[2] : 0)
      if (!(remaining>=0 && remaining<=1275)) throw invalid
    }
    if (code===3 && ((packet[1]&63)<1 || (packet[1]&63)>48)) throw invalid
    recorded=true
  }
  const first = read(0,bytes.length)
  if (first.id!==header || first.open || first.to-first.from>4096) throw invalid
  const docs = [...children(first)].filter(node=>node.id===0x4282)
  if (docs.length!==1 || docs[0].to-docs[0].from!==4 || !matches(bytes,docs[0].from,'webm')) throw invalid
  const body = read(first.to,bytes.length)
  if (body.id!==segment || body.to!==bytes.length) throw invalid
  let at = body.from
  while (at<body.to) {
    const node = read(at,body.to)
    if (node.id!==cluster) {
      if (node.open || node.id===header || node.id===segment) throw invalid
      if (node.id===tracks) {
        if (track) throw invalid
        track = audioTrack(node)
      }
      at=node.to
      continue
    }
    if (!track) throw invalid
    at=node.from
    while (at<node.to) {
      const child = read(at,node.to)
      if (node.open && siblings.includes(child.id)) break
      if (child.open || siblings.includes(child.id) || child.id===header || child.id===segment) throw invalid
      if (child.id===0xa3) block(child)
      if (child.id===0xa0) for (const part of children(child)) if (part.id===0xa1) block(part)
      at=child.to
    }
  }
  if (!recorded) throw invalid
}

function base64(bytes:Uint8Array) {
  // Non-final chunks are a multiple of three so padding only appears once.
  const stride = 3*8192
  let result=''
  for (let i=0; i<bytes.length; i+=stride) {
    result += btoa(String.fromCharCode(...bytes.subarray(i,i+stride)))
  }
  return result
}

function checkName(file:FileItem) {
  if (!file.name.trim() || characterCount(file.name)>256 || /[\ud800-\udfff]/u.test(file.name)) {
    throw new Error('附件名不能为空或超过 256 个字符')
  }
}

type Checked = {kind:'text';text:string} | (Media & {blob:Blob})
async function check(file:FileItem,direct?:Blob):Promise<Checked> {
  const info = format(file)
  if (!info) throw new Error('这个文件仅支持本地预览')
  checkName(file)
  checkSize(info.kind,file.size)
  const blob = await fileBlob(file,direct)
  checkSize(info.kind,blob.size)
  if (info.kind==='text') return {kind:'text',text:await readText(blob)}
  if (info.kind==='image') await checkImage(blob,info.media_type)
  else checkRecording(new Uint8Array(await blob.arrayBuffer()))
  return {...info,blob}
}

function checkTextCount(count:number) {
  if (count > textLimit) throw new Error('一条消息的文本附件总长度不能超过 200 万字符')
}
function checkMediaTotal(total:number) {
  if (total > mediaLimit*2) throw new Error('一条消息的图片和录音总大小不能超过 20 MiB')
}

export function classifyForChat(files:FileItem[]) {
  const accepted:FileItem[] = [], previewOnly:FileItem[] = []
  let media = 0
  for (const file of files) {
    const info = format(file)
    if (!info) { previewOnly.push(file); continue }
    accepted.push(file)
    if (accepted.length > 10) throw new Error('一条消息最多可以发送 10 个附件')
    checkSize(info.kind,file.size)
    if (info.kind!=='text') media += file.size
  }
  checkMediaTotal(media)
  return {accepted,previewOnly}
}

export async function validateForChat(files:FileItem[]):Promise<{accepted:FileItem[];previewOnly:FileItem[]}> {
  const {accepted,previewOnly} = classifyForChat(files)
  let chars = 0
  let media = 0
  for (const file of accepted) {
    const item = await check(file)
    if (item.kind==='text') checkTextCount(chars+=characterCount(item.text))
    else checkMediaTotal(media+=item.blob.size)
  }
  return {accepted,previewOnly}
}

/** Map only when preparing a request. Never persist this object or its base64 data. */
export async function mapAttachment(file:FileItem):Promise<HandoffAttachment> {
  return encode(file,await check(file))
}

// Host-mode inputs live in memory. An explicit Blob avoids looking up a
// server id in the demo's attachment database, even for text and images.
export async function mapDirectAttachments(inputs:{file:FileItem;blob:Blob}[]):Promise<HandoffAttachment[]> {
  const {previewOnly}=classifyForChat(inputs.map(input=>input.file))
  if(previewOnly.length)throw new Error('附件类型不支持发送')
  const results:HandoffAttachment[]=[]
  let chars=0,media=0
  for(const {file,blob} of inputs) {
    if(!(blob instanceof Blob))throw new Error('附件无法读取')
    const item=await check(file,blob)
    if(item.kind==='text')checkTextCount(chars+=characterCount(item.text))
    else checkMediaTotal(media+=item.blob.size)
    results.push(await encode(file,item))
  }
  return results
}

async function encode(file:FileItem,item:Checked):Promise<HandoffAttachment> {
  const name = file.name.trim()
  if (item.kind==='text') {
    checkTextCount(characterCount(item.text))
    return {kind:'text',name,text:item.text}
  }
  const data = base64(new Uint8Array(await item.blob.arrayBuffer()))
  return item.kind==='audio' ? {kind:'audio',name,data,media_type:item.media_type}
    : {kind:'image',name,data,media_type:item.media_type}
}

