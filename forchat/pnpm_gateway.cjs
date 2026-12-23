// The supervisor binds each gateway to one authorized worktree. Preserve the
// surrounding shell's pipeline and return code; never replay the parent script.
const fs = require('node:fs');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const {randomUUID} = require('node:crypto');
const args = process.argv.slice(2);
function main() {
  const tree = fs.realpathSync.native(process.env.FORCHAT_PNPM_TREE);
  const cwd = fs.realpathSync.native(process.cwd());
  const relative = path.relative(tree, cwd);
  if (relative.startsWith('..' + path.sep) || relative === '..' || path.isAbsolute(relative))
    throw Error('pnpm cwd differs from the bound worktree');
  for (let dir = cwd; path.relative(tree,dir); dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir,'package.json')))
      throw Error('nested package has its own manifest; select that package with bash.cwd');
  }
  const firstCommand = args.findIndex(x => !x.startsWith('-'));
  const options = firstCommand < 0 || ['i','install'].includes(args[firstCommand])
    ? args : args.slice(0, firstCommand);
  if (options.includes('--dir') || options.includes('-C') || options.some(x => x.startsWith('--dir=')))
    throw Error('select the package directory with bash.cwd');
  const id = path.join(__dirname, randomUUID());
  fs.writeFileSync(id+'.tmp', JSON.stringify(args));
  fs.renameSync(id+'.tmp', id+'.request');
  const end = Date.now() + Number(process.env.FORCHAT_PNPM_WAIT_MS);
  while (!fs.existsSync(id+'.response')) {
    if (Date.now() >= end) throw Error('managed dependency preparation timed out');
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,50);
  }
  const reply = JSON.parse(fs.readFileSync(id+'.response','utf8'));
  if (!reply.ok) throw Error(reply.note);
  if (reply.install) {console.log(reply.note);return 0;}
  const runtime = path.resolve(tree, process.env.FORCHAT_PNPM_RUNTIME || 'node_modules/.forchat-runtime');
  const node = path.join(runtime,'node.exe');
  const shim = path.join(runtime,'pnpm','bin','forchat-pnpm.js');
  const entry = fs.existsSync(shim) ? shim : path.join(runtime,'pnpm','bin','pnpm.cjs');
  const child = spawnSync(node,[entry, ...args],{
    stdio:'inherit', env:{...process.env, FORCHAT_PNPM_DELEGATED:'1', PATH:runtime+path.delimiter+process.env.PATH}
  });
  if (child.error) throw child.error;
  return child.status ?? 1;
}
try {process.exitCode=main();} catch(e) {console.error(String(e));process.exitCode=1;}
