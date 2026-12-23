// This client runs only inside the extension, never inside the visited page.
self.ForChatApi = (() => {
  const DEFAULT_ENDPOINT = "http://127.0.0.1:8011";

  function normalizeEndpoint(input) {
    const url = new URL(input || DEFAULT_ENDPOINT);
    if (url.protocol !== "http:" || !["localhost", "127.0.0.1"].includes(url.hostname) ||
        url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
      throw new Error("请填写 ForChat 的本机 HTTP 地址，包含端口。");
    }
    return url.origin;
  }

  async function settings() {
    const stored = await chrome.storage.local.get(["endpoint", "token", "workflow", "ruleId", "preferDot"]);
    return { endpoint: stored.endpoint || DEFAULT_ENDPOINT, token: stored.token || "",
      workflow: stored.workflow || "", ruleId: stored.ruleId || "", preferDot: stored.preferDot === true };
  }

  async function request(config, path, payload) {
    const endpoint = normalizeEndpoint(config.endpoint);
    const headers = {};
    if (payload) headers["Content-Type"] = "application/json";
    if (config.token) headers["X-ForChat-Token"] = config.token;
    let response;
    try {
      response = await fetch(endpoint + path, { method: payload ? "POST" : "GET",
        headers, body: payload ? JSON.stringify(payload) : undefined, redirect: "error",
        credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(6000) });
    } catch {
      throw new Error("连接不到 ForChat。请打开桌面端，检查扩展设置里的本机地址。");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) throw new Error(data?.error || "ForChat 请求失败（HTTP " + response.status + "）");
    return data;
  }

  async function rules(config) {
    const data = await request(config, "/triggers/browser-rules");
    if (!Array.isArray(data.rules)) throw new Error("ForChat 返回的规则列表无效。");
    return data.rules;
  }

  async function contentHash(value) {
    const bytes = new TextEncoder().encode(JSON.stringify(value));
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    return Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("");
  }

  async function ingest(config, context, rule) {
    const binding = rule ? { rule_id: rule } : config.workflow ? { workflow: config.workflow } : {};
    const payload = { ...context, ...binding, source: "browser-extension" };
    const identityKeys = Object.keys(payload).filter(key => key !== "frames").sort();
    payload.dedupe_key = await contentHash(Object.fromEntries(identityKeys.map(key => [key, payload[key]])));
    payload.captured_at = new Date().toISOString();
    const result = await request(config, "/plugins/browser/ingest", payload);
    if (typeof result.event?.id !== "string") throw new Error("ForChat 未返回有效的收件记录。请检查连接地址。");
    return result;
  }

  async function captureNote(config, { selection, page_url, page_title, imageDataUrl }) {
    const sourceTitle = Array.from(page_title).slice(0, 240).join("");
    const result = await request(config, "/plugins/notes/capture", {
      text: selection, sourceUrl: page_url, sourceTitle,
      capturedAt: new Date().toISOString(),
      dedupeKey: await contentHash(imageDataUrl ? [page_url, selection, imageDataUrl] : [page_url, selection]),
      ...(imageDataUrl ? { image: { dataUrl: imageDataUrl } } : {}),
    });
    if (typeof result.item?.id !== "string") throw new Error("ForChat 未返回有效的摘录记录。请检查连接地址。");
    return result;
  }

  return { settings, normalizeEndpoint, rules, ingest, captureNote };
})();
