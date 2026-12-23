importScripts("api.js", "capture.js", "image-capture.js");

const menus = [
  ["forchat-note-image", "保存图片到 ForChat 笔记", "image"],
  ["forchat-image", "发送图片链接", "image"],
  ["forchat-note", "摘录到 ForChat 笔记", "selection"],
  ["forchat-selection", "发送选中文字", "selection"],
  ["forchat-page", "发送当前页面", "page"],
  ["forchat-video", "发送视频和当前播放位置", "video"],
  ["forchat-download", "下载视频文件", "video"],
];

function installMenus() {
  chrome.contextMenus.removeAll(() => {
    for (const [id, title, context] of menus) chrome.contextMenus.create({ id, title, contexts: [context] });
  });
}
chrome.runtime.onInstalled.addListener(details => {
  installMenus();
  if (details.reason === "install") chrome.storage.local.set({ preferDot: true });
});
chrome.runtime.onStartup.addListener(installMenus);

function signal(tabId, ok, title) {
  chrome.action.setBadgeBackgroundColor({ tabId, color: ok ? "#367b59" : "#b85144" });
  chrome.action.setBadgeText({ tabId, text: ok ? "✓" : "!" });
  chrome.action.setTitle({ tabId, title });
}

async function handleMenuClick(info, tab) {
  try {
    if (info.menuItemId === "forchat-download") {
      const { download } = await captureTab(tab, info);
      signal(tab.id, true, await downloadVideo(download));
      return;
    }
    const status = info.menuItemId === "forchat-note-image" ? await saveImageNote(tab, info)
      : info.menuItemId === "forchat-note" ? await saveSelectedNote(tab, { info })
        : await deliverTab(tab, { info });
    signal(tab.id, true, status);
  } catch (error) {
    signal(tab.id, false, error.message);
  }
}

chrome.contextMenus.onClicked.addListener(handleMenuClick);
