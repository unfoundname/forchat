/** Half-open UTF-16 ranges in the two original, unnormalised strings. */
export type TextHunk={aStart:number;aEnd:number;bStart:number;bEnd:number}

// Compare complete Unicode scalars and keep CRLF indivisible. Offsets remain
// directly usable by String.slice, DOM ranges and file-source bookmarks.
function token(text:string,i:number) {
  return text.charCodeAt(i)===13&&text.charCodeAt(i+1)===10?0x110000:text.codePointAt(i)!
}
function width(code:number) {return code>0xffff?2:1}
function inside(text:string,i:number) {
  return i>0&&width(token(text,i-1))===2
}
function previous(text:string,end:number) {
  return end-(inside(text,end-1)?2:1)
}

type Path={x:number;y:number;prior?:Path;edit?:TextHunk}
type Budget={steps:number;scans:number}

// Myers' edit frontiers use token diagonals; coordinates on each path are
// UTF-16 offsets. Keep only a bounded edit history, even for a full rewrite.
function edits(a:string,b:string,range:TextHunk,budget:Budget) {
  const {aStart,aEnd,bStart,bEnd}=range
  let layer:Path[]=[{x:aStart,y:bStart}]
  const limit=Math.max(aEnd-aStart,bEnd-bStart)>4096?64:192
  for(let depth=1;depth<=limit;depth++) {
    const next:Path[]=[]
    for(let i=0;i<=depth;i++) {
      if(--budget.steps<0)return
      const down=layer[i],right=layer[i-1]
      const insert=down&&down.y<bEnd&&(!right||right.x===aEnd||down.x>right.x)
      const prior=insert?down:right
      if(!prior||(!insert&&prior.x===aEnd))continue
      let {x,y}=prior
      if(insert)y+=width(token(b,y))
      else x+=width(token(a,x))
      const edit={aStart:prior.x,aEnd:x,bStart:prior.y,bEnd:y}
      while(x<aEnd&&y<bEnd) {
        if(--budget.scans<0)return
        const code=token(a,x)
        if(code!==token(b,y))break
        x+=width(code)
        y+=width(code)
      }
      if(x===aEnd&&y===bEnd) {
        const list=[edit]
        for(let p:Path|undefined=prior;p?.edit;p=p.prior)list.push(p.edit)
        return list.reverse()
      }
      next[i]={x,y,prior,edit}
    }
    layer=next
  }
}

// Split large edits around a verified unchanged substring near the centre.
// In repeated prose prefer the occurrence nearest its expected position.
function anchor(a:string,b:string,{aStart,aEnd,bStart,bEnd}:TextHunk) {
  const size=Math.min(aEnd-aStart,bEnd-bStart)>256?24:6
  const section=b.slice(bStart,bEnd)
  for(const fraction of [.5,.25,.75,.375,.625]) {
    let x=aStart+Math.floor((aEnd-aStart-size)*fraction)
    if(inside(a,x))x--
    const end=x+size+(inside(a,x+size)?1:0)
    const key=a.slice(x,end)
    const near=Math.floor((section.length-key.length)*fraction)
    const left=section.lastIndexOf(key,near),right=section.indexOf(key,near)
    const found=left<0||right>=0&&right-near<near-left?right:left
    if(found<0)continue
    const y=bStart+found
    if(inside(b,y)||inside(b,y+key.length))continue
    return {x,y,size:key.length}
  }
}

// Repeated or blank lines have no unique anchors. When only line endings
// changed, keep each conversion separate, including adjacent empty lines.
function endings(a:string,b:string) {
  const left=/\r\n?|\n/g,right=/\r\n?|\n/g
  const result:TextHunk[]=[]
  for(let i=0;i<8192;i++) {
    const x=left.lastIndex,y=right.lastIndex
    const old=left.exec(a),next=right.exec(b)
    if(!old||!next)return !old&&!next&&a.slice(x)===b.slice(y)?result:undefined
    if(a.slice(x,old.index)!==b.slice(y,next.index))return
    if(old[0]!==next[0])result.push({aStart:old.index,aEnd:left.lastIndex,bStart:next.index,bEnd:right.lastIndex})
  }
}

// Match complete lines before matching individual characters.
function lineIndex(text:string) {
  const lines=new Map<string,number>()
  let start=0
  const breaks=/\r\n?|\n/g
  for(let i=0;i<8192;i++) {
    const match=breaks.exec(text)
    const value=text.slice(start,match?.index??text.length)
    if(value)lines.set(value,lines.has(value)?-1:start)
    if(!match)return lines
    start=breaks.lastIndex
  }
}

// Take the longest ordered chain of unique matching lines. Moving one heading
// must not turn the entire intervening document into a deletion and insertion.
function alignedLines(a:string,b:string) {
  type Pair={x:number;y:number;length:number;prev?:Pair}
  const left=lineIndex(a),right=lineIndex(b)
  const tails:Pair[]=[]
  if(left&&right)for(const [line,x] of left) {
    const y=right.get(line)
    if(x<0||y===undefined||y<0)continue
    let lo=0,hi=tails.length
    while(lo<hi) {
      const mid=(lo+hi)>>>1
      if(tails[mid].y<y)lo=mid+1
      else hi=mid
    }
    tails[lo]={x,y,length:line.length,prev:tails[lo-1]}
  }
  const result:Pair[]=[]
  for(let pair=tails.at(-1);pair;pair=pair.prev)result.push(pair)
  return result.reverse()
}

export function textHunks(a:string,b:string):TextHunk[] {
  if(a===b)return []
  const hunks:TextHunk[]=[]
  const length=a.length+b.length
  const budget={steps:250000,scans:length+Math.max(1000000,Math.min(length*3,6000000))}
  function append(edit:TextHunk) {
    const last=hunks.at(-1)
    if(last&&last.aEnd===edit.aStart&&last.bEnd===edit.bStart) {
      last.aEnd=edit.aEnd
      last.bEnd=edit.bEnd
    } else hunks.push(edit)
  }
  function compare(aStart:number,aEnd:number,bStart:number,bEnd:number,depth:number) {
    while(aStart<aEnd&&bStart<bEnd) {
      const code=token(a,aStart)
      if(code!==token(b,bStart))break
      aStart+=width(code)
      bStart+=width(code)
    }
    while(aEnd>aStart&&bEnd>bStart) {
      const x=previous(a,aEnd),y=previous(b,bEnd)
      const code=token(a,x)
      // Match row breaks forward so an insertion starts on the new line.
      if(code===10||code===13||code===0x110000||code!==token(b,y))break
      aEnd=x
      bEnd=y
    }
    if(aStart===aEnd&&bStart===bEnd)return
    const range={aStart,aEnd,bStart,bEnd}
    if(aStart===aEnd||bStart===bEnd||depth>=16||budget.steps<=0||budget.scans<=0)return append(range)
    const shorter=Math.min(aEnd-aStart,bEnd-bStart)
    const changes=edits(a,b,range,budget)
    if(changes) {
      changes.forEach(append)
      return
    }
    const match=shorter>32?anchor(a,b,range):undefined
    if(!match)return append(range)
    compare(aStart,match.x,bStart,match.y,depth+1)
    compare(match.x+match.size,aEnd,match.y+match.size,bEnd,depth+1)
  }
  let x=0,y=0
  if(/[\r\n]/.test(a)&&/[\r\n]/.test(b)) {
    const breaks=endings(a,b)
    if(breaks)return breaks
    for(const pair of alignedLines(a,b)) {
      compare(x,pair.x,y,pair.y,0)
      x=pair.x+pair.length
      y=pair.y+pair.length
      const code=token(a,x)
      if(x<a.length&&code===token(b,y)) {
        x+=width(code)
        y+=width(code)
      }
    }
  }
  compare(x,a.length,y,b.length,0)
  return hunks
}
