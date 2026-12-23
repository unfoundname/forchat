import type {Root,Parent,Link,Text,InlineCode} from 'mdast'
import {projectReference} from '../records/repositoryPaths'

// Only infer file names that look like project content in prose. A Markdown
// destination or a backtick-delimited path can also contain spaces.
const extensions='md|mdx|markdown|txt|log|pdf|csv|tsv|jsonl?|ya?ml|toml|ini|lock|xml|html?|css|s[ac]ss|less|vue|svelte|[cm]?[jt]sx?|py|rs|go|sql|sh|ps1|bat|cmd|java|kt|swift|cc|cpp|h|cs|png|jpe?g|gif|webp|svg|ico|mp[34]|wav|webm|zip|exe|msi|dmg|apk|docx?|xlsx?|pptx?|patch|diff'
const filename=new RegExp('\\.(?:'+extensions+')(?:[:#]L?\\d+(?::\\d+|-L?\\d+)?)?$','i')
const boundary=String.raw`(^|[\s(\[（【“「"'=，。、：；！？?,;])`
const end=String.raw`(?=$|[\s)\]）】”」"',，。、；！：？!?;:]|\.(?:\s|$))`
const position=String.raw`(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)?`
const driveFile=String.raw`[a-z]:[\\/][\p{L}\p{N}_@.+~ \\/-]{1,1024}?\.(?:`+extensions+')'
const token=String.raw`(?:[a-z]:[\\/]|\.{0,2}[\\/])?[\p{L}\p{N}_@.+~-]+(?:[\\/][\p{L}\p{N}_@.+~-]+)*[\\/]?`
const auto=new RegExp(boundary+'((?:'+driveFile+'|'+token+')'+position+')'+end,'giu')

function looksLikePath(value:string,quoted=false) {
  if(!value||value.length>2048||!projectReference(value))return false
  if(/^(?:node|next|vue|react|express|three|nuxt|electron)\.js$/i.test(value))return false
  if(/^(?:[a-z]:[\\/]|\.?[\\/])|[\\/]$/i.test(value))return true
  if(/^(?:Dockerfile|Makefile|LICENSE|\.gitignore|\.npmrc)$/i.test(value))return true
  if(quoted&&/[\\/]/.test(value))return true
  return filename.test(value)||/^(?:src|lib|docs|tests?|apps|release|assets|public|packages|dist)[\\/]/i.test(value)
}

function reference(node:Text|InlineCode):Link {
  return {type:'link',url:encodeURI(node.value.replace(/[\ud800-\udfff]/gu,'�')),children:[node]}
}
function split(node:Text) {
  const result:(Text|Link)[]=[]
  let offset=0
  for(const hit of node.value.matchAll(auto)) {
    const word=hit[2]
    if(!looksLikePath(word))continue
    const start=hit.index!+hit[1].length
    if(start>offset)result.push({type:'text',value:node.value.slice(offset,start)})
    result.push(reference({type:'text',value:word}))
    offset=start+word.length
  }
  if(!offset)return [node]
  if(offset<node.value.length)result.push({type:'text',value:node.value.slice(offset)})
  return result
}

// Work on parsed text so links, code fences and their labels stay intact.
export function remarkProjectPaths() {
  function walk(parent:Parent) {
    const next:Parent['children']=[]
    for(const child of parent.children) {
      if(child.type==='text')next.push(...split(child))
      else if(child.type==='inlineCode'&&looksLikePath(child.value,true))next.push(reference(child))
      else {
        if('children' in child&&child.type!=='link'&&child.type!=='linkReference')walk(child)
        next.push(child)
      }
    }
    parent.children=next
  }
  return (tree:Root)=>walk(tree)
}

export function destination(raw:string) {
  if(!raw||raw.length>4096||/[\x00-\x1f\x7f]/.test(raw))return
  try {
    if(/^https?:\/\//i.test(raw)) {
      const url=new URL(raw)
      if(!url.username&&!url.password)return {external:url.href}
      return
    }
    const name=decodeURIComponent(raw)
    if(name.startsWith('#')||name.startsWith('?'))return
    if(/^(?!file:\/\/\/|[a-z]:[\\/])[a-z][a-z0-9+.-]*:/i.test(name)&&!filename.test(name))return
    const file=projectReference(name)
    if(file)return {file}
  } catch { /* Invalid encodings are plain text. */ }
}
