// Executed in the isolated world of a user-selected tab/frame by chrome.scripting.
function readPageContext(requestedSource, includeMedia) {
  const visibleArea = video => {
    const rect = video.getBoundingClientRect();
    const width = Math.max(0, Math.min(rect.right, innerWidth) - Math.max(0, rect.left));
    const height = Math.max(0, Math.min(rect.bottom, innerHeight) - Math.max(0, rect.top));
    return width * height;
  };
  const videos = [...document.querySelectorAll("video")].filter(video =>
    requestedSource ? [video.currentSrc, video.src].includes(requestedSource) :
      video.checkVisibility() && visibleArea(video) > 0);
  const score = video => Number(!video.paused && !video.ended) * innerWidth * innerHeight + visibleArea(video);
  const video = videos.sort((first, second) => score(second) - score(first))[0];
  const selection = (window.getSelection()?.toString() || "").slice(0, 20001);
  if (!video) return { selection };
  const source = video.currentSrc || video.src;
  const type = [...video.querySelectorAll("source")].find(item => item.src === source)?.type;
  const media = {
    source,
    mime: type || document.contentType,
    protected: Boolean(video.mediaKeys),
    position: Number.isFinite(video.currentTime) ? Math.floor(video.currentTime) : null,
    duration: Number.isFinite(video.duration) ? Math.ceil(video.duration) : null,
  };
  if (includeMedia) {
    try {
      const captions = Array.from(video.textTracks).filter(track => track.mode === "showing")
        .flatMap(track => Array.from(track.activeCues || [], cue => cue.getCueAsHTML?.().textContent || cue.text || ""));
      media.caption = captions.join(" ").trim().slice(0, 2000);
    } catch { /* Some tracks are unavailable to the isolated world. */ }
    if (!media.protected && video.readyState >= 2 && video.videoWidth && video.videoHeight) {
      try {
        const canvas = document.createElement("canvas");
        const ratio = Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight));
        canvas.width = Math.max(1, Math.round(video.videoWidth * ratio));
        canvas.height = Math.max(1, Math.round(video.videoHeight * ratio));
        canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
        for (const quality of [0.68, 0.42, 0.24]) {
          const data = canvas.toDataURL("image/jpeg", quality);
          if (data.startsWith("data:image/jpeg;base64,") && data.length < 45 * 1024 * 4 / 3) {
            media.frames = [{ seconds: media.position || 0, data_url: data }];
            break;
          }
        }
      } catch { /* Cross-origin video may not permit reading its pixels. */ }
    }
  }
  return { selection, video: media };
}

function webAddress(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}

function downloadableVideo(source, mime) {
  const address = webAddress(source);
  if (!address) return "";
  const path = new URL(address).pathname;
  if (/\.(?:m3u8|mpd)$/i.test(path)) return "";
  return /\.(?:mp4|m4v|webm|ogv|mov)$/i.test(path) || /^video\/(mp4|webm|ogg|quicktime)(;|$)/i.test(mime || "")
    ? address : "";
}

async function captureTab(tab, info, includeMedia = false) {
  const page_url = webAddress(tab?.url || info?.pageUrl);
  if (!tab?.id || !page_url) throw new Error("请打开一个 HTTP 或 HTTPS 网页。");
  const base = { page_url, page_title: tab.title || "" };
  const frameUrl = webAddress(info?.frameUrl);
  if (frameUrl && frameUrl !== page_url) base.frame_url = frameUrl;
  const page = { ...base, type: "page", text: base.page_title };
  switch (info?.menuItemId) {
    case "forchat-page": return { context: page };
    case "forchat-selection":
    case "forchat-note": {
      const selection = info.selectionText || "";
      return { context: { ...base, type: "selection", selection: selection.slice(0, 20000) }, selection };
    }
    case "forchat-image": {
      const url = webAddress(info.srcUrl);
      if (!url) throw new Error("这张图片没有可分享的网络地址。");
      return { context: { ...base, type: "image", url } };
    }
  }
  const target = { tabId: tab.id, frameIds: [info?.frameId || 0] };
  let found;
  try {
    const frames = await chrome.scripting.executeScript({ target, func: readPageContext, args: [info?.srcUrl || "", includeMedia] });
    found = frames[0]?.result;
  } catch {
    // Embedded players may be inaccessible. The explicit browser context still has the source URL.
  }
  const video = found?.video;
  const selection = found?.selection || "";
  if (video || info?.mediaType === "video") {
    const context = { ...base, type: "video" };
    const source = webAddress(video?.source || info?.srcUrl);
    if (source) context.url = source;
    if (video?.position != null) context.position_seconds = video.position;
    if (video?.duration != null) context.duration_seconds = video.duration;
    if (video?.frames) context.frames = video.frames;
    if (video?.caption) context.caption = video.caption;
    return { context, selection, download: video?.protected ? "" : downloadableVideo(source, video?.mime) };
  }
  if (selection.trim()) {
    return { context: { ...base, type: "selection", selection: selection.trim().slice(0, 20000) }, selection };
  }
  return { context: page };
}

async function saveSelectedNote(tab, { info, expected } = {}) {
  const { context, selection } = await captureTab(tab, info);
  if (expected && (context.page_url !== expected.context.page_url || selection !== expected.selection)) {
    throw new Error("所选文字已经变化，请重新打开扩展再保存。");
  }
  if (!selection?.trim()) throw new Error("请先在网页上选中文字。");
  if (selection.length > 20000) throw new Error("所选文字超过 20,000 字符，请分段摘录。");
  const result = await ForChatApi.captureNote(await ForChatApi.settings(), { ...context, selection });
  if (result.duplicate) return "这段摘录已在笔记中。";
  return result.feedback || "已存入 ForChat 笔记。";
}

async function deliverTab(tab, { info, ruleId, note, expected } = {}) {
  const config = await ForChatApi.settings();
  const id = ruleId ?? config.ruleId;
  let rule;
  if (id) {
    rule = (await ForChatApi.rules(config)).find(item => item.id === id);
    if (!rule) throw new Error("选中的浏览器规则已停用或删除，请重新选择。");
  }
  const { context } = await captureTab(tab, info, ["dot", "workflow"].includes(rule?.action));
  if (expected && (expected.page_url !== context.page_url || expected.type !== context.type ||
      expected.url !== context.url || expected.selection !== context.selection)) {
    throw new Error("当前内容已经变化，请重新打开扩展再发送。");
  }
  if (note?.trim()) context.note = note.trim();
  const result = await ForChatApi.ingest(config, context, id);
  if (result.duplicate) return "ForChat 已收到过这条内容。";
  if (result.event.status === "waiting") return "ForChat 已收到，等待确认。";
  if (context.type === "video" && ["dot", "workflow"].includes(rule?.action)) {
    const parts = ["来源页"];
    if (context.position_seconds != null) parts.push("播放位置");
    if (context.frames?.length) parts.push("当前画面");
    if (context.caption) parts.push("当前字幕");
    return "ForChat 已收到" + parts.join("、") + "。";
  }
  return "ForChat 已收到，可在自动化的活动记录查看。";
}

async function downloadVideo(download) {
  if (!download) throw new Error("播放器没有提供可直接保存的视频文件。仍可发送页面和播放位置。");
  await chrome.downloads.download({ url: download, conflictAction: "uniquify" });
  return "已交给浏览器下载。";
}
