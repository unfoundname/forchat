// ForChat's automated Node launcher. The generated application keeps its normal defaults.
'use strict'
const fs = require('node:fs')
const path = require('node:path')
const cp = require('node:child_process')
const { syncBuiltinESMExports } = require('node:module')
const fakeDevice = '--use-fake-device-for-media-stream'
const browser = /^(electron|chrome|chromium|msedge)(?:\.exe)?$/i
const physical = /^--(?:scenario=)?real-(?:mic|microphone|camera|media)(?:=|$)/i

function argumentsFor(file, args, nodeMode) {
  if (nodeMode || !Array.isArray(args) || typeof file !== 'string' || !browser.test(path.basename(file))) return args
  if (args.some(item => physical.test(item))) throw Error('This automated check uses synthetic media. Skip optional physical-device probes.')
  if (args.some(v => String(v).split('=')[0] === fakeDevice)) return args
  return [fakeDevice,...args]
}

// Prefer a project's existing opt-out. This also prevents a synthetic sample being
// recorded as successful hardware evidence by an existing opt-in probe.
function optionalProbes() {
  const entry = process.argv[1]
  if (!entry || !/\.[cm]?js$/i.test(entry)) return
  let source
  try {
    const stat = fs.statSync(entry)
    if (!stat.isFile() || stat.size > 512*1024) return
    source = fs.readFileSync(entry,'utf8')
  } catch { return }
  for (const flag of ['--skip-real-mic','--skip-real-camera','--skip-real-media']) {
    if (source.includes(flag) && !process.argv.includes(flag)) process.argv.push(flag)
  }
}

if (process.versions.electron && process.type === 'browser') {
  // The Electron API is not ready when NODE_OPTIONS preloads run.
  if (!process.argv.some(v=>v.split('=')[0]===fakeDevice) &&
      !process.argv.some(v=>['-v','--version','--help'].includes(v))) {
    throw Error('Launch Electron with --use-fake-device-for-media-stream for this automated check.')
  }
} else if (!process.versions.electron) {
  optionalProbes()
  // Preserve the Node API (including execFile's custom Promise result).
  const originalSpawn=cp.ChildProcess.prototype.spawn
  cp.ChildProcess.prototype.spawn=function(options) {
    if (options?.file && browser.test(path.basename(options.file)) && Array.isArray(options.args)) {
      const [first,...rest]=options.args
      const node=options.envPairs?.some(v=>/^ELECTRON_RUN_AS_NODE=1$/i.test(v))
      options={...options,args:[first,...argumentsFor(options.file,rest,node)]}
    }
    return originalSpawn.call(this,options)
  }
  for (const name of ['spawnSync','execFileSync']) {
    const original = cp[name]
    const adjusted = function(...args) {
      if (typeof args[0]==='string' && browser.test(path.basename(args[0]))) {
        if (!Array.isArray(args[1])) args.splice(1,0,[])
        const node=(args[2]?.env??process.env).ELECTRON_RUN_AS_NODE==='1'
        args[1] = argumentsFor(args[0],args[1],node)
      }
      return Reflect.apply(original,this,args)
    }
    cp[name] = adjusted
  }
  syncBuiltinESMExports()
}
