import { memo, useId } from 'react'

// A local monochrome print for the sample conversation. The contours are
// deterministic so selecting a message never changes the illustration.
function makeScene() {
  let seed = 314
  const rand = () => {
    seed = (seed * 16807) % 2147483647
    return seed / 2147483647
  }
  function ridge(points: number[], roughness: number) {
    const interpolate = (a: number, b: number, scale: number, depth: number): number[] => {
      if (!depth) return [Math.round(a * 10)/10]
      const middle = (a + b) / 2 + (rand() - .5) * scale
      return [...interpolate(a,middle,scale*.59,depth-1),...interpolate(middle,b,scale*.59,depth-1)]
    }
    const heights = points.slice(1).flatMap((next, i) => interpolate(points[i], next, roughness, 6))
    heights.push(points.at(-1)!)
    return 'M0 320L' + heights.map((h,i) => (i * 720/(heights.length-1)).toFixed(1) + ' ' + h).join(' ') + 'V320Z'
  }
  const layers = [
    ridge([105,120,73,92,141,154,128,105,131,112,64,100,81],34),
    ridge([99,128,141,149,123,155,177,188,154,146,134,120,139],27),
    ridge([189,210,192,181,206,195,204,180,179,144,123,96,84],17),
    ridge([120,149,161,192,208,226,218,235,247,260,260,280,290],15),
    ridge([250,248,273,254,254,240,237,214,205,176,186,161,151],17),
  ]
  const tree = (x:number, base:number, h:number) => {
    let path = 'M' + x + ' ' + base
    for (let i=0;i<17;i++) {
      const y = base - h + h*i/17
      const width = (i+1)/17*h*(.11+rand()*.14)
      path += `M${x.toFixed(1)},${(y-h*.16).toFixed(1)}l-${width.toFixed(1)} ${(h*.24).toFixed(1)}l${width.toFixed(1)} -${(h*.05).toFixed(1)}l${width.toFixed(1)} ${(h*.06).toFixed(1)}Z`
    }
    return path
  }
  const forest = Array.from({length:94},(_,i) => {
    const x = i * 8
    const y = 308 - x*.047 + 18*Math.sin(x/126)
    const h = (1+Math.cos(x/115)) * (rand()*45+13) + 7 + 23*rand()
    return tree(x,y,h)
  }).join(' ')
  return { layers, forest }
}

const scene = makeScene()
export const Landscape = memo(function Landscape() {
  const uid = useId().replace(/:/g, '')
  return <svg viewBox="0 0 720 300" aria-label="远山和松林版画" role="img" className="landscape">
    <defs>
      <linearGradient id={uid+'sky'} x1="0" x2="0" y1="0" y2="1">
        <stop stopColor="#cacaca"/><stop offset=".51" stopColor="#fafafa"/>
      </linearGradient>
      {['#afafaf','#888','#666','#404040','#222'].map((tone,i) =>
        <linearGradient key={tone} id={uid+i} x1="0" y1="0" x2=".12" y2=".75">
          <stop stopColor={tone}/><stop offset="1" stopColor={i<4 ? '#efefef' : '#aaa'}/>
        </linearGradient>)}
      <filter id={uid+'grain'}><feTurbulence type="fractalNoise" baseFrequency=".85" numOctaves="3" stitchTiles="stitch"/></filter>
    </defs>
    <rect width="720" height="300" fill={`url(#${uid}sky)`}/>
    <circle cx="470" cy="78" r="40" fill="#fff"/>
    {scene.layers.map((d,i) => <path key={i} d={d} fill={`url(#${uid+i})`}/>)}
    <path d="M0 291q130-40 239 10t250-19 231-59v96H0Z" fill="#3b3b3b"/>
    <path d={scene.forest} fill="#222"/>
    <path d="M0 300v-12q166 31 330 8t390-46v50Z" fill="#202020"/>
    <path d="m303 64q7-2 10 3 2-8 10-9m8 20q3-1 7 2 1-5 6-6m-63-2q4-1 6 2 1-5 8-5"
      fill="none" stroke="#333" strokeWidth="2" strokeLinecap="round"/>
    <rect width="720" height="300" opacity=".25" filter={`url(#${uid}grain)`} style={{ mixBlendMode: 'multiply' }}/>
  </svg>
})

