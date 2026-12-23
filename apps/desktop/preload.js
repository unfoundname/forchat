const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("forchat", {
  isElectron: true,
  browser: process.isMainFrame ? {
    command: (id, command) => ipcRenderer.invoke("forchat:browsing", id, command),
    subscribe(callback) {
      const receive = (_event, payload) => callback(payload);
      ipcRenderer.on("forchat:browsing", receive);
      return () => ipcRenderer.removeListener("forchat:browsing", receive);
    },
  } : undefined,
  windowControls: process.isMainFrame && process.argv.includes("--forchat-caption") ? {
    minimize: () => ipcRenderer.invoke("forchat:window", "minimize"),
    toggleMaximize: () => ipcRenderer.invoke("forchat:window", "toggleMaximize"),
    close: () => ipcRenderer.invoke("forchat:window", "close"),
    onMaximized(callback) {
      // Native changes (drag, double-click, Windows shortcuts) also reach the renderer.
      let pending = true;
      const change = (_event, maximized) => {
        pending = false;
        callback(maximized);
      };
      ipcRenderer.on("forchat:maximized", change);
      ipcRenderer.invoke("forchat:window", "isMaximized").then(maximized => {
        if (pending) callback(maximized);
      });
      return () => {
        pending = false;
        ipcRenderer.removeListener("forchat:maximized", change);
      };
    },
  } : undefined,
  openCaptureExtension: () => ipcRenderer.invoke("forchat:connector-folder", "browser-extension"),
  chooseNotesFolder: () => ipcRenderer.invoke("forchat:choose-path", "notes"),
  chooseProjectFolder: () => ipcRenderer.invoke("forchat:choose-path", "project"),
  chooseSSHFile: (purpose) => ipcRenderer.invoke("forchat:choose-path", purpose),
  openProjectFolder: (projectId) => ipcRenderer.invoke("forchat:project-folder", projectId),
  openDingTalkBridge: () => ipcRenderer.invoke("forchat:connector-folder", "dingtalk-bridge"),
  logs: {
    open: () => ipcRenderer.invoke("forchat:logs", "open"),
    export: () => ipcRenderer.invoke("forchat:logs", "export"),
  },
});
