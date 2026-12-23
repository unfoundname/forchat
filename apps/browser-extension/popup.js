const $ = id => document.getElementById(id);
const kinds = { page: "当前网页", selection: "选中的文字", video: "当前视频" };
let tab, capture, config, rules = [];
let sending = false, savingNote = false, loadedRules = false;

function setStatus(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}

function timeAt(seconds) {
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function updateAction() {
  const id = $("rule").value;
  const binding = rules.find(rule => rule.id === id);
  $("send").disabled = !capture || !loadedRules || sending || savingNote || Boolean(id && !binding);
  $("send").textContent = sending ? "正在发送…" : binding?.action === "dot" ? "交给 Dot"
    : id || config?.workflow ? "按规则发送" : "收进收件箱";
  $("save-note").disabled = sending || savingNote;
  $("save-note").textContent = savingNote ? "正在保存…" : capture?.context.type === "video" ? "摘录文字" : "存入笔记";
}

async function readContext() {
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  capture = await captureTab(tab);
  const value = capture.context;
  $("heading").textContent = kinds[value.type] || "当前网页";
  $("context-title").textContent = value.page_title || value.page_url;
  const host = new URL(value.page_url).hostname;
  $("context-detail").textContent = value.type === "selection" ? value.selection :
    [host, value.position_seconds != null ? "播放位置 " + timeAt(value.position_seconds) : "",
      value.type === "video" && !capture.download ? "播放器未提供可直接下载的文件" : ""].filter(Boolean).join(" · ");
  $("download").hidden = !capture.download;
  $("save-note").hidden = !capture.selection?.trim();
  updateAction();
}

async function loadRules() {
  config = await ForChatApi.settings();
  if (config.workflow) $("rule").options[0].textContent = "使用原有工作流 · " + config.workflow;
  try {
    rules = await ForChatApi.rules(config);
    for (const rule of rules) $("rule").add(new Option(rule.name, rule.id));
  } finally {
    if (config.ruleId && !rules.some(rule => rule.id === config.ruleId)) {
      $("rule").add(new Option("原规则不可用，重新选择…", config.ruleId));
      $("rule").lastElementChild.disabled = true;
    }
    const useDefault = config.preferDot && !config.ruleId && !config.workflow && rules.some(rule => rule.id === "browser-dot");
    $("rule").value = useDefault ? "browser-dot" : config.ruleId;
    $("rule").disabled = false;
    loadedRules = true;
    updateAction();
  }
}

readContext().catch(error => { $("context-title").textContent = error.message; });
loadRules().catch(error => setStatus(error.message, true));

$("rule").addEventListener("change", async () => {
  updateAction();
  try { await chrome.storage.local.set({ ruleId: $("rule").value, preferDot: false }); }
  catch (error) { setStatus(error.message, true); }
});

$("send").addEventListener("click", async () => {
  sending = true;
  updateAction();
  try {
    const currentTab = await chrome.tabs.get(tab.id);
    setStatus(await deliverTab(currentTab, { ruleId: $("rule").value, note: $("note").value, expected: capture.context }));
  } catch (error) { setStatus(error.message, true); }
  finally { sending = false; updateAction(); }
});

$("save-note").addEventListener("click", async () => {
  savingNote = true;
  updateAction();
  try {
    const currentTab = await chrome.tabs.get(tab.id);
    setStatus(await saveSelectedNote(currentTab, { expected: capture }));
  } catch (error) { setStatus(error.message, true); }
  finally { savingNote = false; updateAction(); }
});

$("download").addEventListener("click", async () => {
  $("download").disabled = true;
  try { setStatus(await downloadVideo(capture.download)); }
  catch (error) { setStatus(error.message, true); }
  finally { $("download").disabled = false; }
});
