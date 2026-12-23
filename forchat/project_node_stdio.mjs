// Loaded inside ForChat's Windows project processes. Node normalizes
// spawnSync/execSync arguments before this seam and decodes the result after it.
import { Worker, MessageChannel, receiveMessageOnPort, isMainThread } from 'node:worker_threads';
import fs, { writeFileSync } from 'node:fs';
import { join, basename, sep, relative, isAbsolute, resolve } from 'node:path';
import { createRequire, syncBuiltinESMExports } from 'node:module';

if (import.meta.url.startsWith('file:') && process.env.FORCHAT_TEST_MEDIA === 'synthetic') {
  createRequire(import.meta.url)('./test_media.cjs');
}

// JS realpath walks from the drive root, which AppContainer cannot enumerate.
// The native implementation canonicalizes an accessible handle and preserves
// pnpm's junction-based dependency resolution.
const jsRealpath = fs.realpathSync;
const drive = process.env.FORCHAT_NODE_PROJECT_DRIVE;
const project = process.env.FORCHAT_SANDBOX_WORKSPACE;
function projectPath(value) {
  if (!drive || !project || typeof value !== 'string' || !isAbsolute(value)) return value;
  const suffix = relative(project, value);
  return suffix === '..' || suffix.startsWith('..' + sep) || isAbsolute(suffix) ? value : resolve(drive, suffix);
}
if (drive && isMainThread) {
  process.chdir(projectPath(process.cwd()));
  if (process.argv[1]) process.argv[1] = projectPath(process.argv[1]);
  const gateway = process.env.FORCHAT_PNPM_GATEWAY;
  if (gateway && /[\\/]pnpm[\\/]bin[\\/](?:forchat-pnpm\.js|pnpm\.[cm]js)$/i.test(process.argv[1] || '')) {
    if (process.env.FORCHAT_PNPM_DELEGATED === '1') {
      delete process.env.FORCHAT_PNPM_DELEGATED;
    } else {
      createRequire(import.meta.url.startsWith('file:') ? import.meta.url : resolve(process.cwd(),'package.json'))(projectPath(gateway));
      process.exit(process.exitCode || 0);
    }
  }
  for (const key of ['TMP','TEMP','TMPDIR','npm_config_cache','ELECTRON_CACHE','electron_config_cache','ELECTRON_BUILDER_CACHE']) {
    if (process.env[key]) process.env[key] = projectPath(process.env[key]);
  }
}
if (drive) {
  // Node 22 cannot enumerate the bare synthetic drive root through libuv.
  // The equivalent dot path enumerates the same directory without broadening access.
  const directoryPath = value => typeof value === 'string'
    && /^[a-z]:[\\/]+$/i.test(value)
    && value.slice(0, 2).toUpperCase() === drive.slice(0, 2).toUpperCase() ? drive + '.' : value;
  for (const [owner, method] of [[fs, 'readdir'], [fs, 'readdirSync'], [fs.promises, 'readdir']]) {
    const original = owner[method];
    owner[method] = (path, ...options) => original(directoryPath(path), ...options);
  }
}
fs.realpathSync = Object.assign(function projectRealpath(path, options) {
  try { return projectPath(jsRealpath(path, options)); }
  catch (e) {
    if (e.code !== 'EPERM' && e.code !== 'EACCES') throw e;
    return projectPath(jsRealpath.native(path, options));
  }
}, {native: (path, options) => projectPath(jsRealpath.native(path, options))});
const nativeAsyncRealpath = fs.realpath.native;
function projectRealpathAsync(path, options, callback) {
  if (typeof options === 'function') { callback = options; options = undefined; }
  return nativeAsyncRealpath(path, options, (err, resolved) => callback(err, projectPath(resolved)));
}
fs.realpath = Object.assign(projectRealpathAsync, {native: projectRealpathAsync});
const promiseRealpath = fs.promises.realpath;
fs.promises.realpath = async (path, options) => projectPath(await promiseRealpath(path, options));
syncBuiltinESMExports();

// PowerShell can filter a compiler stream down to zero matches. Preserve the
// first diagnostic at the producer, before the shell has a chance to discard it.
if (isMainThread && process.env.FORCHAT_COMMAND_WITNESS) {
  const directory = process.env.FORCHAT_COMMAND_WITNESS;
  let first = '', diagnostic = '';
  const samples = {stdout: '', stderr: ''};
  for (const [label, stream] of Object.entries({stdout: process.stdout, stderr: process.stderr})) {
    const write = stream.write;
    let carry = '';
    stream.write = function observedWrite(chunk, ...args) {
      const result = write.call(this, chunk, ...args);
      if (!diagnostic || samples[label].length < 4096) {
        const text = typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('utf8');
        samples[label] += text.slice(0, 4096 - samples[label].length);
        if (diagnostic) return result;
        for (const line of (carry + text).split(/\r?\n/)) {
          if (!first && line.trim()) first = line.slice(0, 800);
          if (/\berror TS\d+\b|\berror:\s*\S|\bfatal\b|could not resolve|^\s*(?:FAIL\b|✖|not ok\b)/i.test(line)) {
            diagnostic = line.slice(0, 1200);
            break;
          }
        }
        carry = text.endsWith('\n') ? '' : (carry + text).split('\n').pop().slice(-1200);
      }
      return result;
    };
  }
  process.on('uncaughtExceptionMonitor', err => {
    if (!diagnostic) diagnostic = String(err).slice(0, 1200);
  });
  process.on('exit', code => {
    if (!code) return;
    try {
      writeFileSync(join(directory, process.pid + '.json'), JSON.stringify({
        program: basename(process.argv[1] || process.execPath), exit: code, diagnostic, first, ...samples,
      }), {flag: 'wx'});
    } catch { /* Diagnostic capture must not change the child exit status. */ }
  });
}

// Native libuv allocates anonymous stdio pairs in \\?\pipe\uv, where an
// AppContainer gets ACCESS_DENIED. Bind server ends in its LOCAL namespace,
// then pass the connected client descriptors to the ordinary Node launcher.
function installLocalPipes(require) {
  const {ChildProcess} = require('node:child_process');
  const {createServer} = require('node:net');
  const {randomUUID} = require('node:crypto');
  const {openSync, closeSync, writeSync} = require('node:fs');
  const {PassThrough} = require('node:stream');
  const installed = Symbol.for('forchat.localChildPipes');
  if (ChildProcess.prototype[installed]) return;
  const spawn = ChildProcess.prototype.spawn;

  function endpoint(index) {
    const name = '\\\\.\\pipe\\LOCAL\\forchat-' + randomUUID();
    const stream = new PassThrough();
    // A write-restricted token can read but cannot open libuv's default
    // output pipe for writing. Authenticate our own endpoint before
    // forwarding any bytes and never share the input side.
    const nonce = index > 0 && process.env.FORCHAT_SANDBOX_MODE === 'local-write'
      ? Buffer.from(randomUUID()) : null;
    let socket, referenced = true;
    function accept(connected) {
      socket = connected;
      server.close();
      if (!referenced) socket.unref();
      if (stream.destroyed) return socket.destroy();
      socket.on('error', err => stream.destroy(err));
      if (index === 0) {
        stream.pipe(socket);
        socket.on('end', () => socket.end());
        socket.on('close', () => stream.destroy());
      } else {
        socket.pipe(stream);
        socket.on('end', () => socket.end());
        socket.on('close', () => stream.end());
      }
    }
    const server = createServer({allowHalfOpen: true}, connected => {
      if (!nonce) return accept(connected);
      connected.on('error', () => connected.destroy());
      connected.once('data', data => {
        if (!data.subarray(0, nonce.length).equals(nonce)) return connected.destroy();
        connected.pause();
        if (data.length > nonce.length) connected.unshift(data.subarray(nonce.length));
        accept(connected);
      });
    });
    stream.ref = () => { referenced = true; (socket || server).ref(); return stream; };
    stream.unref = () => { referenced = false; (socket || server).unref(); return stream; };
    stream.once('close', () => {
      if (index !== 0 || !stream.readableEnded) socket?.destroy();
      if (server.listening) server.close();
    });
    server.on('error', err => stream.destroy(err));
    server.listen(nonce ? {path:name, writableAll:true} : name);
    let fd;
    try {
      fd = openSync(name, index === 0 ? 'r' : 'w');
      if (nonce) writeSync(fd, nonce);
      return {index, stream, fd};
    } catch (error) {
      if (fd !== undefined) closeSync(fd);
      server.close();
      throw error;
    }
  }

  ChildProcess.prototype.spawn = function localSpawn(options) {
    const requested = options.stdio ?? 'pipe';
    if (!Array.isArray(requested) && requested !== 'pipe' && requested !== 'overlapped') {
      return spawn.call(this, options);
    }
    const stdio = Array.isArray(requested) ? Array.from(requested) : Array(3).fill(requested);
    while (stdio.length < 3) stdio.push(undefined);
    const ends = [];
    try {
      for (let i = 0; i < stdio.length; i++) {
        const item = stdio[i] ?? (i < 3 ? 'pipe' : 'ignore');
        if (item === 'pipe' || item === 'overlapped' || (typeof item === 'number' && item < 0)) {
          const end = endpoint(i);
          ends.push(end);
          stdio[i] = end.fd;
        }
      }
      const result = spawn.call(this, {...options, stdio});
      for (const {index, stream} of ends) {
        this.stdio[index] = stream;
        if (index < 3) this[['stdin', 'stdout', 'stderr'][index]] = stream;
        if (index > 0 && this.pid) {
          // Node's close event waits for all captured streams, also on fast exits.
          this._closesNeeded++;
          stream.once('close', () => {
            if (++this._closesGot === this._closesNeeded) this.emit('close', this.exitCode, this.signalCode);
          });
        }
      }
      if (!this.pid) for (const {stream} of ends) stream.destroy();
      return result;
    } catch (error) {
      for (const {stream} of ends) stream.destroy();
      // The managed preload is imported from a data URL. Keep the actual
      // native error visible when a caller retains only the end of a log.
      if (typeof error?.stack === 'string') {
        const readable = error.stack.replace(/data:text\/javascript;base64,[A-Za-z0-9+/=]+/g,
                                             'forchat-project-node-stdio.mjs');
        const location = [options.file, options.cwd].map(value => JSON.stringify(String(value).slice(0, 512)));
        const diagnostic = `ForChat child process: code=${error.code || '-'} errno=${error.errno ?? '-'} ` +
          `syscall=${error.syscall || '-'} executable=${location[0]} cwd=${location[1]}`;
        const firstLine = readable.indexOf('\n');
        error.stack = firstLine < 0 ? readable + '\n' + diagnostic :
          readable.slice(0, firstLine) + '\n' + diagnostic + readable.slice(firstLine);
      }
      throw error;
    } finally {
      for (const {fd} of ends) closeSync(fd);
    }
  };
  Object.defineProperty(ChildProcess.prototype, installed, {value: true});
}
installLocalPipes(createRequire(process.execPath));

function serve({options, port, state}) {
  const {ChildProcess} = require('node:child_process');
  const {getSystemErrorMap} = require('node:util');
  const child = new ChildProcess();
  const chunks = options.stdio.map(() => []);
  let total = 0, error, timer, finished = false;
  function errno(code) {
    for (const [number, entry] of getSystemErrorMap()) if (entry[0] === code) return number;
    return -1;
  }
  function stop(code) {
    if (error) return;
    error = errno(code);
    if (child.pid) child.kill(options.killSignal || 'SIGTERM');
    for (const stream of child.stdio || []) stream?.destroy();
  }
  function finish(status, signal) {
    if (finished) return;
    finished = true;
    process.removeListener('exit', notifyExit);
    clearTimeout(timer);
    const output = child.pid ? chunks.map((parts, i) =>
      options.stdio[i].writable ? Buffer.concat(parts) : null) : null;
    port.postMessage({status, signal, output, pid: child.pid || 0, error});
    Atomics.store(state, 0, 2);
    Atomics.notify(state, 0);
    port.close();
  }
  const notifyExit = () => { Atomics.store(state, 0, 2); Atomics.notify(state, 0); };
  process.once('exit', notifyExit);
  child.once('error', err => { error ??= errno(err.code); finish(null, null); });
  child.once('close', finish);
  Atomics.store(state, 0, 1);
  Atomics.notify(state, 0);
  try {
    const stdio = options.stdio.map(spec => spec.fd ?? spec.type);
    child.spawn({...options, stdio});
    for (const [i, spec] of options.stdio.entries()) {
      const stream = child.stdio[i];
      if (!stream) continue;
      stream.on('error', err => { if (err.code !== 'EPIPE') stop(err.code); });
      if (spec.readable) stream.end(spec.input || undefined);
      else stream.on('data', bytes => {
        if (error) return;
        chunks[i].push(bytes);
        total += bytes.length;
        if (options.maxBuffer > 0 && total > options.maxBuffer) stop('ENOBUFS');
      });
    }
    if (options.timeout > 0) timer = setTimeout(() => stop('ETIMEDOUT'), options.timeout);
  } catch (err) {
    error = typeof err.errno === 'number' ? err.errno : errno(err.code);
    finish(null, null);
  }
}

let broker;
const binding = process.binding('spawn_sync');
const nativeSpawn = binding.spawn;
binding.spawn = function projectSpawn(options) {
  if (!options.stdio.some(s => s.type === 'pipe' || s.type === 'overlapped')) return nativeSpawn(options);
  const {port1, port2} = new MessageChannel();
  const state = new Int32Array(new SharedArrayBuffer(4));
  // Transport only native spawn options, never arbitrary user properties or handles.
  const config = {};
  for (const key of ['file','args','cwd','envPairs','detached','windowsHide','windowsVerbatimArguments',
                     'uid','gid','killSignal','timeout','maxBuffer']) config[key] = options[key];
  config.stdio = options.stdio.map(spec => spec.type === 'wrap' ?
    {type: 'fd', fd: spec._stdio?.fd ?? spec.handle?.fd} : spec);
  if (config.stdio.some(spec => spec.type === 'fd' && !(spec.fd >= 0))) {
    return {pid: 0, status: null, signal: null, output: null, error: process.binding('uv').UV_EINVAL};
  }
  if (!broker) {
    const init = '(' + installLocalPipes.toString() + ')(require);' +
      "require('node:worker_threads').parentPort.on('message'," + serve.toString() + ')';
    broker = new Worker(init, {eval: true, execArgv: [],
      resourceLimits: {maxOldGenerationSizeMb: 32, maxYoungGenerationSizeMb: 4, stackSizeMb: 2}});
    broker.unref();
  }
  broker.postMessage({options: config, state, port: port2}, [port2]);
  try {
    if (Atomics.wait(state, 0, 0, 10000) === 'timed-out') throw new Error('Project pipe service did not initialize');
    while (Atomics.load(state, 0) === 1) Atomics.wait(state, 0, 1);
    const result = receiveMessageOnPort(port1)?.message;
    if (!result) throw new Error('Project pipe service exited without a result');
    if (result.output) result.output = result.output.map(bytes => bytes == null ? null : Buffer.from(bytes));
    return result;
  } finally {
    port1.close();
  }
};
//# sourceURL=forchat-project-node-stdio.mjs
