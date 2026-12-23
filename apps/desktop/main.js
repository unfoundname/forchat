const { app, BrowserWindow, dialog, ipcMain, screen, shell, Tray, Menu, nativeImage } = require("electron");
const { registerBrowser, disposeBrowsers } = require("./browser.js");
const { randomBytes } = require("node:crypto");
const workspaceToken = randomBytes(32).toString("hex");
// Windows + Electron running from an elevated/restricted desktop can fail to
// start the Chromium sandbox. Keep the Python sidecar sandbox separate; disable
// only Chromium's renderer sandbox so the shell always reaches the UI.
app.commandLine.appendSwitch("no-sandbox");
const { spawn } = require("node:child_process");
const net = require("node:net");
const fs = require("node:fs");
const path = require("node:path");
const { desktopPython } = require("./scripts/python_runtime.cjs");

const repoRoot = app.isPackaged
  ? process.resourcesPath
  : path.resolve(__dirname, "..", "..");
const bootLog = path.join(app.getPath("temp"), "forchat-packaged-boot.log");
function boot(message) {
  try {
    fs.appendFileSync(bootLog, `${new Date().toISOString()} ${message}\n`, "utf8");
  } catch (_) {}
}
boot(`boot packaged=${app.isPackaged} resources=${process.resourcesPath} cwd=${process.cwd()}`);
process.on("uncaughtException", (error) => boot(`uncaught ${error.stack || error}`));
process.on("unhandledRejection", (error) => boot(`rejection ${error?.stack || error}`));
const sidecarRoot = path.join(process.resourcesPath, "sidecar");
const sidecarBinary = path.join(
  sidecarRoot,
  process.platform === "win32" ? "forchat-sidecar.exe" : "forchat-sidecar",
);
let server = null;
let win = null;
let quitting = false;
let restartTimer = null;
let workbenchOrigin = null;
let tray = null;
let opening = null;
let lastView = null;

function serviceRequest(url, options = {}) {
  const target = new URL(url, workbenchOrigin);
  if (target.origin !== workbenchOrigin) throw new Error("Invalid service origin");
  const token = process.env.FORCHAT_SERVER_TOKEN;
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return fetch(target, { cache: "no-store", ...options, headers, redirect: "error" });
}

function connectWorkbench(contents) {
  const token = process.env.FORCHAT_SERVER_TOKEN;
  // Give only this window's main document access to the sidecar. In particular,
  // an untrusted HTML preview in a child frame never inherits the credential.
  const entry = (url) => url.origin === workbenchOrigin && ["/ui/", "/ui/index.html"].includes(url.pathname);
  contents.on("will-navigate", (event, url) => {
    if (!entry(new URL(url))) event.preventDefault();
  });
  contents.session.webRequest.onBeforeSendHeaders({ urls: ["http://127.0.0.1/*"] }, (request, next) => {
    const target = new URL(request.url);
    if (request.webContentsId === contents.id && target.origin === workbenchOrigin &&
        (request.resourceType === "mainFrame" ? entry(target) :
          request.frame === contents.mainFrame && entry(new URL(contents.mainFrame.url)))) {
      if (token) request.requestHeaders.Authorization = `Bearer ${token}`;
      if (target.pathname === "/workspace" || /^\/projects\/[^/]+\/workspace\//.test(target.pathname) ||
          /^\/runs\/[^/]+\/(?:diagnostics|test-media)$/.test(target.pathname)) {
        request.requestHeaders["X-ForChat-Workspace-Token"] = workspaceToken;
      }
    }
    next({ requestHeaders: request.requestHeaders });
  });
}

function freePort(preferred = 8011) {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", (error) => {
      if (preferred && ["EADDRINUSE", "EACCES"].includes(error.code)) resolve(freePort(0));
      else reject(error);
    });
    probe.listen(preferred, "127.0.0.1", () => {
      const port = probe.address().port;
      probe.close(() => resolve(port));
    });
  });
}

function logPath() {
  const dir = path.join(app.getPath("userData"), "logs");
  fs.mkdirSync(dir, { recursive: true });
  return path.join(dir, `forchat-${new Date().toISOString().slice(0, 10)}.log`);
}

function writeLog(text) {
  try {
    fs.appendFileSync(logPath(), `${new Date().toISOString()} ${text}\n`, "utf8");
  } catch (_) {}
}

async function waitHealth(url, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await serviceRequest(url, { signal: AbortSignal.timeout(1500) });
      if (res.ok) return;
    } catch (_) {}
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`forchat server did not become healthy: ${url}`);
}

function startServer(port, attempt = 0) {
  const external = process.env.FORCHAT_SIDECAR || "";
  const useSidecar = external ? fs.existsSync(external) : fs.existsSync(sidecarBinary);
  const env = { ...process.env, PYTHONUNBUFFERED: "1", PYTHONDONTWRITEBYTECODE: "1" };
  const command = useSidecar ? (external || sidecarBinary) : desktopPython(env);
  const args = useSidecar ? ["--serve", String(port)] : ["-m", "forchat", "--serve", String(port)];
  const cwd = useSidecar ? path.dirname(command) : repoRoot;
  env.FORCHAT_DESKTOP_HOST_PID = String(process.pid);
  env.FORCHAT_DESKTOP_CONTROL = "stdin";
  env.FORCHAT_WORKSPACE_TOKEN = workspaceToken;
  env.FORCHAT_LOG_THINKING ??= "1";
  env.FORCHAT_NOTES_CONFIG ??= path.join(app.getPath("userData"), "notes-library.json");
  if (useSidecar) {
    env.FORCHAT_UI_ROOT = path.join(path.dirname(command), "ui");
    // Reuse the desktop runtime only when the Worker's own interpreter is missing.
    // Keep the sidecar and project environment free of build-time PYTHONPATH changes.
    const fallback = desktopPython({ ...env });
    if (path.isAbsolute(fallback) && fs.existsSync(fallback)) env.FORCHAT_PYTHON = fallback;
  }
  boot(`server command=${command} args=${args.join(" ")} cwd=${cwd} exists=${fs.existsSync(command)}`);
  const child = spawn(command, args, {
    cwd,
    env,
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
  });
  child.stdin.on("error", error => writeLog(`[server] control pipe: ${error.message}`));
  child.stdout.on("data", (data) => writeLog(`[server] ${data.toString().trimEnd()}`));
  child.stderr.on("data", (data) => writeLog(`[server:err] ${data.toString().trimEnd()}`));
  const startedAt = Date.now();
  child.on("error", error => writeLog(`[server] spawn failed: ${error.message}`));
  child.once("close", (code, signal) => {
    writeLog(`[server] exited code=${code} signal=${signal}`);
    if (child !== server) return;
    server = null;
    if (quitting) return;
    const retry = Date.now() - startedAt > 30000 ? 0 : attempt;
    const delay = Math.min(30000, 500 * 2 ** Math.min(6, retry));
    writeLog(`[server] restarting on port ${port} in ${delay}ms`);
    restartTimer = setTimeout(() => {
      restartTimer = null;
      if (!quitting && !server) server = startServer(port, retry + 1);
    }, delay);
  });
  return child;
}

function stopServer() {
  quitting = true;
  clearTimeout(restartTimer);
  if (!server) return;
  const pid = server.pid;
  try {
    if (process.platform === "win32") {
      spawn("taskkill", ["/pid", String(pid), "/T", "/F"], {
        stdio: "ignore",
        windowsHide: true,
      });
    } else {
      server.kill("SIGTERM");
    }
  } catch (_) {}
  server = null;
}

async function createWindow() {
  if (!workbenchOrigin) {
    const port = await freePort();
    workbenchOrigin = `http://127.0.0.1:${port}`;
    server = startServer(port);
  }
  const base = workbenchOrigin;
  boot(`waiting health ${base}`);
  await waitHealth(`${base}/health`);
  boot(`health ok ${base}`);

  const workArea = screen.getPrimaryDisplay().workAreaSize;
  const workbenchCaption = process.platform === "win32";
  win = new BrowserWindow({
    width: Math.min(1600, Math.max(1100, workArea.width - 64)),
    height: Math.min(1000, Math.max(700, workArea.height - 64)),
    minWidth: 600,
    minHeight: 520,
    title: "ForChat",
    ...(workbenchCaption ? { frame: false } : { titleBarStyle: "hidden", titleBarOverlay: { height: 36 } }),
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      plugins: true,
      preload: path.join(__dirname, "preload.js"),
      additionalArguments: workbenchCaption ? ["--forchat-caption"] : [],
    },
  });

  connectWorkbench(win.webContents);
  const owner = win;
  owner.webContents.on("did-start-navigation", details => {
    if (details.isMainFrame && !details.isSameDocument) disposeBrowsers(owner);
  });
  owner.webContents.on("will-prevent-unload", event => {
    const choice = dialog.showMessageBoxSync(owner, {
      type: "warning", buttons: ["继续编辑", "放弃修改并离开"], defaultId: 0, cancelId: 0,
      message: "还有未保存的文件", detail: "离开工作台将丢失编辑器中尚未保存的更改。",
    });
    if (choice === 1) event.preventDefault();
  });
  owner.on("closed", () => disposeBrowsers(owner));
  if (workbenchCaption) {
    const target = win;
    const update = () => target.webContents.send("forchat:maximized", target.isMaximized());
    target.on("maximize", update);
    target.on("unmaximize", update);
  }
  win.webContents.setWindowOpenHandler(({ url }) => {
    try {
      const link = new URL(url);
      if ((link.protocol === "https:" || link.protocol === "http:") && !link.username && !link.password) {
        shell.openExternal(link.href).catch(() => writeLog("Could not open an external link"));
      }
    } catch {}
    return { action: "deny" };
  });

  owner.on("close", () => {
    const current = new URL(owner.webContents.getURL() || base);
    if (current.origin === base && current.pathname === "/ui/") lastView = current.href;
  });
  owner.on("closed", () => {
    writeLog("[lifecycle] workbench closed; scheduler remains available");
    if (win === owner) win = null;
  });
  win.webContents.on("render-process-gone", (_event, details) => {
    writeLog(`[lifecycle] renderer gone reason=${details.reason} exit=${details.exitCode}`);
  });
  writeLog(`[lifecycle] desktop started pid=${process.pid} renderer=${win.webContents.getOSProcessId()}`);
  const location = new URL("/ui/", base);
  if (process.env.FORCHAT_OPEN_PROJECT) location.searchParams.set("project", process.env.FORCHAT_OPEN_PROJECT);
  if (process.env.FORCHAT_OPEN_SESSION) location.searchParams.set("session", process.env.FORCHAT_OPEN_SESSION);
  if (process.env.FORCHAT_OPEN_WORKER) location.searchParams.set("worker", process.env.FORCHAT_OPEN_WORKER);
  if (process.env.FORCHAT_OPEN_RUN) location.searchParams.set("run", process.env.FORCHAT_OPEN_RUN);
  if (process.env.FORCHAT_OPEN_WORKFLOW) location.searchParams.set("workflow", process.env.FORCHAT_OPEN_WORKFLOW);
  if (process.env.FORCHAT_OPEN_PLUGIN) location.searchParams.set("plugin", process.env.FORCHAT_OPEN_PLUGIN);
  if (process.env.FORCHAT_OPEN_PAGE) location.searchParams.set("page", process.env.FORCHAT_OPEN_PAGE);
  if (lastView) location.href = lastView;
  const entry = await serviceRequest(location, { signal: AbortSignal.timeout(8000) });
  await entry.body?.cancel();
  if (!entry.ok) {
    throw new Error(`办公桌加载失败（HTTP ${entry.status}）。请检查前端构建和 FORCHAT_UI_ROOT。`);
  }
  await win.loadURL(location.href);
}

function requireWorkbenchWindow(event) {
  if (!win || event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame) {
    throw new Error("只能从 ForChat 主窗口调用桌面功能");
  }
  const page = new URL(event.senderFrame.url);
  if (page.origin !== workbenchOrigin || !["/ui/", "/ui/index.html"].includes(page.pathname)) {
    throw new Error("只能从 ForChat 工作区调用桌面功能");
  }
  return win;
}

registerBrowser(requireWorkbenchWindow, serviceRequest);

ipcMain.handle("forchat:window", (event, action) => {
  const target = requireWorkbenchWindow(event);
  switch (action) {
    case "isMaximized": return target.isMaximized();
    case "minimize": return target.minimize();
    case "toggleMaximize": return target.isMaximized() ? target.unmaximize() : target.maximize();
    case "close": return target.close();
    default: throw new Error("未知的窗口操作");
  }
});

ipcMain.handle("forchat:connector-folder", async (event, name) => {
  requireWorkbenchWindow(event);
  if (!["browser-extension", "dingtalk-bridge"].includes(name)) throw new Error("未知的接入程序");
  const folder = path.join(repoRoot, app.isPackaged ? "" : "apps", name);
  const error = await shell.openPath(folder);
  if (error) throw new Error(error);
});

ipcMain.handle("forchat:choose-path", async (event, purpose) => {
  const window = requireWorkbenchWindow(event);
  const choices = new Map([
    ["notes", "选择笔记总目录"], ["project", "选择项目工作目录"],
    ["identityFile", "选择本机 SSH 私钥"], ["knownHostsFile", "选择已核对的 known_hosts 文件"],
  ]);
  if (!choices.has(purpose)) throw new Error("未知的路径选择用途");
  const ssh = purpose === "identityFile" || purpose === "knownHostsFile";
  const result = await dialog.showOpenDialog(window, {
    title: choices.get(purpose),
    ...(ssh ? { defaultPath: path.join(app.getPath("home"), ".ssh") } : {}),
    properties: ssh ? ["openFile"] : ["openDirectory", "createDirectory"],
  });
  return result.canceled ? null : result.filePaths[0] ?? null;
});

ipcMain.handle("forchat:project-folder", async (event, projectId) => {
  requireWorkbenchWindow(event);
  if (typeof projectId !== "string" || !/^[a-z0-9][\w-]{0,63}$/i.test(projectId)) throw new Error("无效的项目");
  const response = await serviceRequest(`/projects/${projectId}/source`, {
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error("找不到此项目的工作目录");
  const { source } = await response.json();
  if (typeof source !== "string" || !path.isAbsolute(source)) throw new Error("工作目录不可用");
  const stat = await fs.promises.lstat(source);
  if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error("工作目录不可用");
  const error = await shell.openPath(source);
  if (error) throw new Error("未能打开工作目录");
});

ipcMain.handle("forchat:logs", async (event, action) => {
  requireWorkbenchWindow(event);
  const current = logPath();
  const folder = path.dirname(current);
  if (action === "open") {
    await shell.openPath(folder);
    return { ok: true, path: folder };
  }
  const result = await dialog.showSaveDialog({
    defaultPath: path.join(app.getPath("desktop"), "forchat.log"),
    filters: [{ name: "Log", extensions: ["log", "txt"] }],
  });
  if (result.canceled || !result.filePath) return { ok: false };
  fs.copyFileSync(current, result.filePath);
  return { ok: true, path: result.filePath };
});

function showWorkbench() {
  if (quitting || opening) return opening;
  if (win && !win.isDestroyed()) {
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
    return;
  }
  opening = createWindow().catch((error) => {
    writeLog(`[fatal] ${error.stack || error}`);
    dialog.showErrorBox("ForChat failed to start", `${error.message}\n\n${logPath()}`);
    if (win && !win.isDestroyed()) win.destroy();
    if (!server && !restartTimer) app.quit();
  }).finally(() => { opening = null; });
  return opening;
}

function backgroundHost() {
  const icon = nativeImage.createFromPath(path.join(__dirname, "build", "icon.ico"));
  tray = new Tray(icon);
  tray.setToolTip("ForChat · 后台调度运行中");
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: "打开 ForChat", click: showWorkbench },
    { type: "separator" },
    { label: "退出并停止后台任务", click: () => app.quit() },
  ]));
  tray.on("click", showWorkbench);
  app.on("activate", showWorkbench);
  showWorkbench();
}

// One owner per Electron data directory. Reopening never starts another scheduler.
if (app.requestSingleInstanceLock && !app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => { if (tray) showWorkbench(); });
  app.whenReady().then(backgroundHost);
}

app.on("will-quit", event => {
  clearTimeout(restartTimer);
  if (!server) {
    quitting = true;
    return;
  }
  event.preventDefault();
  if (quitting) return;
  quitting = true;
  writeLog("[lifecycle] waiting for service cleanup");
  const child = server;
  const force = setTimeout(() => {
    if (server !== child) return;
    writeLog("[lifecycle] service cleanup timed out");
    stopServer();
    app.quit();
  }, 8000);
  child.once("close", () => {
    clearTimeout(force);
    if (!server) app.quit();
  });
  child.stdin.end("shutdown\n");
});
// Explicit Quit still drains the service. Closing a view never sends shutdown.
app.on("window-all-closed", () => {});
process.on("exit", stopServer);
