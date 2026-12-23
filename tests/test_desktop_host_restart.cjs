const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createRequire } = require("node:module");

const directory = path.resolve(__dirname, "../apps/desktop");
const entry = path.join(directory, "main.js");
const desktopRequire = createRequire(entry);

function harness() {
  const source = fs.readFileSync(entry, "utf8");
  const children = [];
  const handlers = new Map();
  const appEvents = new EventEmitter();
  let quits = 0;
  const electron = {
    app: { commandLine: {appendSwitch() {}}, getPath: () => ".", whenReady: () => ({then() {}}), on: appEvents.on.bind(appEvents), quit() { quits++; } },
    ipcMain: {handle: (channel, handle) => handlers.set(channel, handle)},
  };
  let retry;
  const context = {
    __dirname: directory, URL,
    process: {resourcesPath: ".", env: {}, platform: "win32", cwd: () => ".", on() {}},
    require(id) {
      if (id === "electron") return electron;
      if (id === "./browser.js") return {registerBrowser() {}, disposeBrowsers() {}};
      if (id === "node:fs") return {appendFileSync() {}, mkdirSync() {}, existsSync: () => false};
      if (id === "node:child_process") return {spawn(command, args, options) {
        const stdin = Object.assign(new EventEmitter(), {end(data) { this.last = data; }});
        const child = Object.assign(new EventEmitter(), {stdin, stdout: new EventEmitter(), stderr: new EventEmitter()});
        children.push({command,args,options,child});
        return child;
      }};
      return desktopRequire(id);
    },
    setTimeout(fn) { retry = fn; return fn; },
    clearTimeout(timer) { if (timer === retry) retry = null; },
  };
  vm.runInNewContext(source + `
    this.start = () => { server = startServer(54321); };
    this.quit = stopServer;
    this.attach = (target, origin) => { win = target; workbenchOrigin = origin; };
  `, context);
  return {children, handlers, context, appEvents, get quits() { return quits; }, get retry() { return retry; }};
}

test("normal desktop quit gives the sidecar time to release plugins without restarting", () => {
  const host = harness();
  host.context.start();
  const {child,options} = host.children[0];
  assert.equal(options.env.FORCHAT_DESKTOP_CONTROL, "stdin");
  let blocked = 0;
  host.appEvents.emit("will-quit", {preventDefault(){blocked++}});
  assert.equal(blocked, 1);
  assert.equal(child.stdin.last, "shutdown\n");
  assert.equal(host.quits, 0);
  child.emit("close", 0);
  assert.equal(host.quits, 1);
  assert.equal(host.children.length, 1);
  assert.equal(host.retry, null);
});

test("desktop forces cleanup only after a stalled shutdown", () => {
  const host = harness();
  host.context.start();
  host.appEvents.emit("will-quit", {preventDefault() {}});
  assert.equal(host.children.length, 1);
  host.retry();
  assert.equal(host.children[1].command, "taskkill");
  assert.equal(host.quits, 1);
});

test("desktop replaces a stopped sidecar on the same port and cancels a pending restart on quit", () => {
  const host = harness();
  const {children,context} = host;
  context.start();
  children[0].child.emit("close", 73);
  assert.equal(children.length, 1);
  host.retry();
  assert.equal(children.length, 2);
  assert.deepEqual(children[1].args, children[0].args);
  assert.equal(children[1].options.windowsHide, true);
  children[1].child.emit("close", 1);
  context.quit();
  assert.equal(host.retry, null);
});

test("only the workbench main document may operate its own window", () => {
  const {context,handlers} = harness();
  const frame = {url:"http://127.0.0.1:5012/ui/?page=workflows"};
  const sender = {mainFrame:frame};
  const event = {sender,senderFrame:frame};
  const calls = [];
  let maximized = false;
  context.attach({
    webContents:sender, isMaximized:()=>maximized,
    minimize:()=>calls.push("minimize"), close:()=>calls.push("close"),
    maximize(){maximized=true;calls.push("maximize");},
    unmaximize(){maximized=false;calls.push("restore");},
  }, new URL(frame.url).origin);
  const action = handlers.get("forchat:window");
  action(event,"minimize");
  action(event,"toggleMaximize");
  assert.equal(action(event,"isMaximized"),true);
  action(event,"toggleMaximize");
  assert.equal(action(event,"isMaximized"),false);
  action(event,"close");
  assert.throws(()=>action(event,"invalid"));
  assert.throws(()=>action({...event,senderFrame:{...frame}},"close"));
  assert.throws(()=>action({...event,sender:{mainFrame:frame}},"close"));
  frame.url="http://127.0.0.1:5012/ui/assets/foreign.html";
  assert.throws(()=>action(event,"close"));
  assert.deepEqual(calls,["minimize","maximize","restore","close"]);
});

test("preload tracks native maximize changes and discards a stale initial reply", async () => {
  const preload = fs.readFileSync(path.join(directory,"preload.js"),"utf8");
  const ipcRenderer = new EventEmitter();
  let resolve;
  ipcRenderer.invoke = () => new Promise(done=>{resolve=done;});
  function expose(argv,isMainFrame) {
    let api;
    const contextBridge = {exposeInMainWorld(_key,value){api=value;}};
    vm.runInNewContext(preload,{process:{argv,isMainFrame},require:()=>({contextBridge,ipcRenderer})});
    return api.windowControls;
  }
  assert.equal(expose([],true),undefined);
  assert.equal(expose(["--forchat-caption"],false),undefined);
  const controls = expose(["--forchat-caption"],true);
  const changes = [];
  const unsubscribe = controls.onMaximized(value=>changes.push(value));
  ipcRenderer.emit("forchat:maximized",{},true);
  resolve(false);
  await Promise.resolve();
  unsubscribe();
  assert.equal(ipcRenderer.listenerCount("forchat:maximized"),0);
  assert.deepEqual(changes,[true]);
});

test("closing the last workbench window keeps the scheduler and its control pipe alive", () => {
  const host = harness();
  host.context.start();
  host.appEvents.emit("window-all-closed");
  assert.equal(host.quits, 0);
  assert.equal(host.children.length, 1);
  assert.equal(host.children[0].child.stdin.last, undefined);
  host.appEvents.emit("will-quit", { preventDefault() {} });
  assert.equal(host.children[0].child.stdin.last, "shutdown\n");
});
