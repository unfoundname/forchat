// This function runs in the selected tab's isolated world. It reads only the
// loaded image whose source matches the browser's context-menu target.
async function readNoteImage(source, fallback = null) {
  const images = [...document.images].filter(image =>
    image.complete && image.naturalWidth && image.naturalHeight &&
    [image.currentSrc, image.src].includes(source));
  const visibleBounds = image => {
    if (!image.checkVisibility({ opacityProperty: true, visibilityProperty: true }) ||
        window.visualViewport?.scale !== 1) return null;
    const style = getComputedStyle(image);
    if (style.objectFit !== "fill" && style.objectFit !== "cover") return null;
    if (style.transform !== "none") return null;
    const rect = image.getBoundingClientRect();
    const inset = (edge, kind) => Number.parseFloat(style[kind + edge]) || 0;
    const left = Math.max(0, rect.left + inset("LeftWidth", "border") + inset("Left", "padding"));
    const top = Math.max(0, rect.top + inset("TopWidth", "border") + inset("Top", "padding"));
    const right = Math.min(innerWidth, rect.right - inset("RightWidth", "border") - inset("Right", "padding"));
    const bottom = Math.min(innerHeight, rect.bottom - inset("BottomWidth", "border") - inset("Bottom", "padding"));
    if (right - left < 2 || bottom - top < 2) return null;
    for (const x of [0.15, 0.5, 0.85]) {
      for (const y of [0.15, 0.5, 0.85]) {
        if (document.elementFromPoint(left + (right - left) * x, top + (bottom - top) * y) !== image) return null;
      }
    }
    return { left, top, right, bottom, viewportWidth: innerWidth, viewportHeight: innerHeight };
  };

  const hovered = images.find(image => image.matches(":hover"));
  const visible = images.map(image => ({ image, bounds: visibleBounds(image) })).filter(entry => entry.bounds);
  const selected = hovered ? visible.find(entry => entry.image === hovered) : visible.length === 1 ? visible[0] : null;
  const image = selected?.image || hovered || images[0];
  if (!image) return null;
  const alt = Array.from(image.alt.trim()).slice(0, 2000).join("");
  const limit = 2 * 1024 * 1024 * 4 / 3;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  function encode(bitmap, x, y, width, height) {
    const ratio = Math.min(1, 3072 / Math.max(width, height));
    canvas.width = Math.max(1, Math.floor(width * ratio));
    canvas.height = Math.max(1, Math.floor(height * ratio));
    ctx.drawImage(bitmap, x, y, width, height, 0, 0, canvas.width, canvas.height);
    if (canvas.width * canvas.height <= 2_000_000) {
      const png = canvas.toDataURL("image/png");
      if (png.length <= limit) return png;
    }
    for (const quality of [0.93, 0.78, 0.58, 0.38]) {
      const webp = canvas.toDataURL("image/webp", quality);
      if (webp.length <= limit) return webp;
    }
    return null;
  }

  if (!fallback) {
    try {
      const dataUrl = encode(image, 0, 0, image.naturalWidth, image.naturalHeight);
      if (dataUrl) return { dataUrl, alt };
    } catch { /* Loaded cross-origin image pixels can taint a canvas. */ }
    return selected ? { bounds: selected.bounds } : null;
  }
  const sameBounds = bounds => bounds && Object.keys(bounds).every(key => bounds[key] === fallback.bounds[key]);
  if (!selected || !sameBounds(selected.bounds)) return null;
  const bytes = Uint8Array.from(atob(fallback.screenshot.slice("data:image/png;base64,".length)), byte => byte.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
  try {
    if (!sameBounds(visibleBounds(image))) return null;
    const { left, top, right, bottom, viewportWidth, viewportHeight } = selected.bounds;
    const scaleX = bitmap.width / viewportWidth;
    const scaleY = bitmap.height / viewportHeight;
    const x = Math.ceil(left * scaleX);
    const y = Math.ceil(top * scaleY);
    const width = Math.floor(right * scaleX) - x;
    const height = Math.floor(bottom * scaleY) - y;
    return width > 0 && height > 0 ? { dataUrl: encode(bitmap, x, y, width, height), alt } : null;
  } finally {
    bitmap.close();
  }
}

async function saveImageNote(tab, info) {
  const page_url = webAddress(tab?.url || info.pageUrl);
  const sourceUrl = info.srcUrl;
  if (!tab?.id || !page_url || !sourceUrl) throw new Error("请在网页图片上点右键保存。");
  const [initial] = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [info.frameId || 0] }, func: readNoteImage, args: [sourceUrl],
  });
  let image = initial?.result;
  let cropped = false;
  if (!image?.dataUrl && image?.bounds && initial.frameId === 0 && initial.documentId) {
    const active = async () => (await chrome.tabs.query({ active: true, windowId: tab.windowId }))[0]?.id === tab.id;
    if (!await active()) throw new Error("请保持图片所在的标签页打开后再保存。");
    const screenshot = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
    if (!await active()) throw new Error("标签页已经切换，请重新选择图片。");
    if (screenshot.startsWith("data:image/png;base64,")) {
      const [captured] = await chrome.scripting.executeScript({
        target: { tabId: tab.id, documentIds: [initial.documentId] },
        func: readNoteImage,
        args: [sourceUrl, { screenshot, bounds: image.bounds }],
      });
      image = captured?.result;
      cropped = true;
    }
  }
  if (!image?.dataUrl) throw new Error("无法读取这张图片。请在新标签页打开图片，再右键保存。");
  const result = await ForChatApi.captureNote(await ForChatApi.settings(), {
    page_url, page_title: tab.title || "", selection: image.alt || undefined, imageDataUrl: image.dataUrl,
  });
  if (result.duplicate) return "这张图片已在笔记中。";
  return cropped ? "已将图片的可见部分存入笔记。" : "已将图片存入笔记。";
}
