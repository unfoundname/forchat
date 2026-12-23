// The same key always renders the same shape across the graph, details and future panels.
export const glyphCatalog = {
  control: '项目主控', orchestrator: '协调', compass: '规划', chip: '计算',
  browser: '页面', terminal: '终端', server: '服务', database: '数据库',
  audio: '音频', headset: '通话', design: '设计', image: '图片',
  test: '测试', review: '审查', branch: '版本管理', archive: '归档',
  document: '文档', book: '阅读', write: '写作', search: '检索',
} as const
export type GlyphName = keyof typeof glyphCatalog

// All glyphs share a 64-unit isometric grid. Face colors are inverted with the theme.
const top = 'var(--face)'
const side = 'var(--side)'
const edge = 'var(--edge)'
const ink = 'var(--graph-ink)'
const mid = 'var(--mid)'

function Tile({ y, dark = false }: { y: number; dark?: boolean }) {
  return <g transform={`translate(0 ${y})`}>
    <path d="M6 14v5q0 2 2 3l21 11q3 1.5 6 0l21-11q2-1 2-3v-5" fill={dark ? ink : side}/>
    <path d="M32 28v5.5l3-.5 21-11q2-1 2-3v-5" fill={dark ? ink : edge}/>
    <path d="M8 12 29 1q3-1.5 6 0l21 11q4 2 0 4L35 27q-3 1.5-6 0L8 16q-4-2 0-4Z"
      fill={dark ? 'var(--graph-bold)' : top}/>
  </g>
}

function WindowGlyph({ terminal = false }: { terminal?: boolean }) {
  return <>
    <path d="m7 18 6-3 38 11 5 13-6 4-36-19Z" fill={side}/>
    <path d="M9 16 47 5q3-1 5 0l4 2q2 1 2 3v31q0 3-2 4l-6 3Z" fill={edge}/>
    <path d="M9 16 47 5q3-1 5 0l4 2-5 2L8 22Z" fill={top}/>
    <g transform="matrix(1 -.29 0 1 6 17)">
      <rect width="46" height="40" rx="3.5" fill={top}/>
      <path d="M0 9h46"/>
      {[5, 9, 13].map(x => <circle key={x} cx={x} cy="4.7" r=".95" fill={ink} stroke="none"/>)}
      {terminal ? <>
        <rect x="3" y="12" width="40" height="25" rx="1.5" fill={ink} stroke="none"/>
        <path d="m9 19 6 5-6 5m10 0h10" fill="none" stroke={top} strokeWidth="2.3"/>
      </> : <>
        <rect x="5" y="14" width="12" height="20" rx="1.4" fill={side}/>
        <rect x="22" y="14" width="18" height="9" rx="1.4" fill={mid}/>
        <path d="M22 28h17m-17 5h11"/>
      </>}
    </g>
  </>
}

function Book({ write = false }: { write?: boolean }) {
  return <>
    <path d="M9 16 32 4l21 10 2 33-24 13L9 49Z" fill={side}/>
    <path d="m9 16 23 11 23-12-23-11Z" fill={top}/>
    <path d="M9 16v33l23 11V27Z" fill={mid}/>
    <path d="M32 27v33l23-13V15Z" fill={top}/>
    <path d="m14 19 0 32m23-19 13-7m-13 13 13-7m-13 13 8-4" fill="none"/>
    {write && <path d="m33 3-5 21-6 6-1-8 5-21Z" fill={top}/>}
  </>
}

function Glass() {
  return <g transform="rotate(-10 32 32)">
    <path d="M36 38 50 57q5 3 8-4L43 33Z" fill={mid}/>
    <circle cx="28" cy="25" r="20" fill={side}/>
    <ellipse cx="25" cy="26" rx="18" ry="20" fill={top}/>
    <ellipse cx="25" cy="26" rx="13" ry="15" fill={side}/>
    <path d="M17 27q0-9 9-11" stroke={top} strokeWidth="4" fill="none"/>
  </g>
}

function Shape({ glyph }: { glyph: GlyphName }) {
  switch (glyph) {
    case 'control': return <>
      <Tile y={25}/><Tile y={15}/><Tile y={5} dark/>
      <g stroke={top} fill="none" strokeWidth="2.1">
        <path d="m21 19 11-6 11 6-11 6Z"/>
        <path d="m26.5 16 11 6m-11 0 11-6"/>
      </g>
    </>
    case 'orchestrator': return <>
      <Tile y={24}/>
      <path d="M15 38l17-9 17 9m-17-9v18" fill="none" strokeWidth="2.4"/>
      {[[15,38],[32,47],[49,38]].map(([x,y]) =>
        <circle key={x} cx={x} cy={y} r="3.2" fill={ink}/>)}
      <path d="M19 11 32 4l13 7v13l-13 7-13-7Z" fill={mid}/>
      <path d="m19 11 13 7 13-7-13-7Z" fill={top}/>
      <path d="M32 18v13l13-7V11Z" fill={ink}/>
    </>
    case 'compass': return <>
      <path d="M6 28v8a26 18 0 0 0 52 0v-8" fill={edge}/>
      <ellipse cx="32" cy="28" rx="26" ry="18" fill={top}/>
      <ellipse cx="32" cy="28" rx="21" ry="13" fill={side}/>
      <path d="M13 28h4m30 0h4M32 16v2m0 20v2"/>
      <path d="M17 40 28 25l19-10-11 16Z" fill={top}/>
      <path d="M28 25 47 15 36 31Z" fill={ink}/>
    </>
    case 'chip': return <>
      <g strokeWidth="2.5">
        {[0,1,2,3].map(i => <path key={i} d={`M${9+i*5} ${24-i*3}l-5-3 M${40+i*5} ${41-i*3}l5 3 M${9+i*5} ${32+i*3}l-5 3 M${40+i*5} ${15+i*3}l5-3`}/>)}
      </g>
      <path d="m9 29 23-13 23 13v9L32 51 9 38Z" fill={mid}/>
      <path d="M32 43v8l23-13v-9Z" fill={edge}/>
      <path d="m9 29 23-13 23 13-23 14Z" fill={top}/>
      <path d="m19 25 13-7 13 7v5l-13 8-13-8Z" fill={ink}/>
      <path d="m19 25 13-8 13 8-13 8Z" fill={side}/>
    </>
    case 'archive': return <>
      <path d="M10 21v25l22 12 22-12V21Z" fill={side}/>
      <path d="M32 32v26l22-12V21Z" fill={mid}/>
      <path d="M6 16v8l26 14 26-14v-8" fill={edge}/>
      <path d="m6 16 26-13 26 13-26 14Z" fill={top}/>
      <path d="M6 16v8l26 14v-8Z" fill={side}/>
      <path d="m32 15 9-4m-25 25 10 5" strokeWidth="3"/>
    </>
    case 'document': return <>
      <path d="m15 13 25-8 13 10v31L19 57l-6-3Z" fill={edge}/>
      <path d="M10 15 35 7l13 10v30L10 59Z" fill={top}/>
      <path d="M35 7v14l13-4Z" fill={mid}/>
      <path d="m17 26 11-3.5m-11 11 23-7m-23 14 23-7m-23 14 16-5" fill="none"/>
    </>
    case 'image': return <>
      <path d="M7 19 52 5l6 3v36L13 58l-6-3Z" fill={side}/>
      <g transform="matrix(1 -.31 0 1 12 22)">
        <rect width="46" height="36" rx="2" fill={top}/>
        <rect x="5" y="5" width="36" height="26" fill={side}/>
        <path d="m5 27 10-11 8 8 8-12 10 13v6H5Z" fill={mid}/>
        <circle cx="21" cy="12" r="3" fill={top}/>
      </g>
    </>
    case 'headset': return <>
      <path d="M7 40V28C7 5 33-4 49 10c6 5 9 12 9 22v6h-7v-6c0-19-16-24-28-18-8 4-9 10-9 17v9Z" fill={mid}/>
      <path d="M12 37v-7C12 11 30 2 43 10" fill="none"/>
      <path d="m44 32 7-4 7 4v15l-7 4-7-3Z" fill={side}/>
      <path d="M44 32l7 3v16l-7-3Z" fill={ink}/>
      <path d="m6 36 8-4 9 5v17l-8 4-9-5Z" fill={top}/>
      <path d="m6 36 9 5v17l-9-5Z" fill={mid}/>
      <path d="m15 41 8-4v17l-8 4Z" fill={ink}/>
      <path d="M54 42v3q0 7-7 9l-10 3" fill="none" strokeWidth="2.4"/>
      <path d="m30 55 10-3v6l-10 3Z" fill={ink}/>
    </>
    case 'branch': return <>
      <Tile y={24}/>
      <path d="M22 40V14m0 20c0-12 21-9 21-20V9" fill="none" strokeWidth="3.3"/>
      {[[22,14],[43,9],[22,40]].map(([x,y]) => <g key={y}>
        <ellipse cx={x+3} cy={y-1} rx="6" ry="7" fill={edge}/>
        <ellipse cx={x} cy={y} rx="6" ry="7" fill={top}/>
        <ellipse cx={x} cy={y} rx="1.5" ry="2" fill={ink}/>
      </g>)}
    </>
    case 'design': return <>
      <Tile y={23}/>
      <g transform="matrix(.93 .49 -.93 .49 32 7)">
        <rect width="27" height="27" fill={top} strokeWidth="2.1" />
        <circle cx="13.5" cy="13.5" r="8" fill={mid} strokeWidth="2.2"/>
        {[[0,0],[27,0],[0,27],[27,27]].map(([x,y]) =>
          <rect key={x + '-' + y} x={x-2.7} y={y-2.7} width="5.4" height="5.4" fill={top}/>)}
      </g>
    </>
    case 'browser': return <WindowGlyph/>
    case 'terminal': return <WindowGlyph terminal/>
    case 'book': return <Book/>
    case 'write': return <Book write/>
    case 'search': return <Glass/>
    case 'audio': return <>
      <Tile y={24}/>
      {[13,25,38,22,12].map((h,i) => {
        const x = 16 + i*8, y = 44 - i*3
        return <g key={i}>
          <path d={`M${x} ${y-h}v${h}l3 1.5 3-1.5v-${h}l-3-1.5Z`} fill={top}/>
          <path d={`M${x} ${y-h}l3 1.5v${h}l-3-1.5Z`} fill={mid}/>
        </g>
      })}
    </>
    case 'server': return <>
      {[29,16,3].map(y => <g key={y} transform={`translate(0 ${y})`}>
        <path d="M8 13v10l23 12 25-13V12" fill={side}/>
        <path d="M31 25v10l25-13V12" fill={mid}/>
        <path d="M8 13 33 1l23 11-25 13Z" fill={top}/>
        <path d="m13 20 5 2.6m17 5.4 15-8"/>
      </g>)}
    </>
    case 'database': return <>
      {[34,22,10].map(y => <g key={y} transform={`translate(0 ${y})`}>
        <path d="M10 4v12a22 10 0 0 0 44 0V4" fill={side}/>
        <ellipse cx="32" cy="4" rx="22" ry="10" fill={top}/>
        <path d="M44 18l4-1.7"/>
      </g>)}
    </>
    case 'review': return <>
      <path d="M8 16 15 12Q31 9 39 3q8 7 18 8v13q0 20-20 32l-7 4Z" fill={mid}/>
      <path d="M8 16Q22 14 30 7q8 7 19 8v13q0 20-19 32Q8 47 8 29Z" fill={top}/>
      <path d="M13 20Q24 18 30 13q6 5 14 6v9q0 15-14 25-17-11-17-24Z" fill={side}/>
      <path d="m20 32 7 6 11-14" strokeWidth="3" fill="none"/>
    </>
    case 'test': return <>
      <path d="M24 10 31 6l11 4v16l15 21q2 4-2 6l-8 4H15q-9 0-5-8l14-22Z" fill={side}/>
      <path d="M24 10h12v18l14 23q3 6-4 6H13q-6 0-3-7l14-23Z" fill={top}/>
      <path d="M22 38q7-5 15 0l8 14H15Z" fill={mid}/>
      <path d="M21 7 28 3h16v6l-7 4H21Z" fill={top}/>
      <path d="M21 7h16v6m0-6 7-4" fill="none"/>
      <circle cx="27" cy="44" r="2.3" fill={top}/><circle cx="32" cy="31" r="1.5" fill={side}/>
    </>
    default: return glyph satisfies never
  }
}

export function Glyph({ glyph }: { glyph: GlyphName }) {
  return <svg className="glyph" viewBox="0 0 64 64" aria-hidden="true" stroke={ink}
    strokeWidth="1.9" strokeLinejoin="round" strokeLinecap="round">
    <Shape glyph={glyph}/>
  </svg>
}
