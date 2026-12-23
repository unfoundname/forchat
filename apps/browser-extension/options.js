const $ = id => document.getElementById(id);
ForChatApi.settings().then(config => {
  $("endpoint").value = config.endpoint;
  $("token").value = config.token;
  $("workflow").value = config.workflow;
  $("legacy").hidden = !config.workflow;
});

$("form").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    const endpoint = ForChatApi.normalizeEndpoint($("endpoint").value.trim());
    await chrome.storage.local.set({ endpoint, token: $("token").value.trim(), workflow: $("workflow").value.trim() });
    $("status").textContent = "连接设置已保存。";
    $("status").classList.remove("error");
  } catch (error) {
    $("status").textContent = error.message;
    $("status").classList.add("error");
  }
});
