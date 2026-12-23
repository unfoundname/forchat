"""Deliver DingTalk Stream text callbacks to one user-configured ForChat rule."""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
from urllib.parse import urlsplit


def message_event(data: dict) -> dict | None:
    if data.get("msgtype") != "text":
        return None
    text = (data.get("text") or {}).get("content", "").strip()
    message_id = data.get("msgId")
    if not text or not isinstance(message_id, str) or not message_id:
        return None
    return {"type": "message", "source": "dingtalk", "text": text,
            "conversation_id": data.get("conversationId", ""), "conversation_title": data.get("conversationTitle", ""),
            "dedupe_key": message_id}


def hook_address(url: str):
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname not in ("127.0.0.1", "localhost", "::1")
            or target.username or target.password or target.query or target.fragment
            or not re.fullmatch(r"/triggers/hooks/[A-Za-z0-9_-]+", target.path)):
        raise ValueError("请使用从本机 ForChat 的外部消息规则复制的接收地址")
    return target


def deliver(target, key: str, event: dict):
    conn = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
    try:
        headers = {"Content-Type": "application/json", "X-ForChat-Hook-Key": key}
        if token := os.environ.get("FORCHAT_SERVER_TOKEN"):
            headers["Authorization"] = "Bearer " + token
        conn.request("POST", target.path, json.dumps(event, ensure_ascii=False).encode(), headers)
        response = conn.getresponse()
        if response.status not in (200, 201):
            raise RuntimeError(f"ForChat 收件失败（HTTP {response.status}）")
    finally:
        conn.close()


def main():
    import dingtalk_stream as sdk

    names = ("DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET", "FORCHAT_HOOK_URL", "FORCHAT_HOOK_KEY")
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise SystemExit("请设置环境变量 " + ", ".join(missing))
    client_id, secret, url, key = (os.environ[name] for name in names)
    target = hook_address(url)

    class InboxHandler(sdk.ChatbotHandler):
        async def process(self, callback):
            event = message_event(callback.data)
            if event:
                try:
                    await asyncio.to_thread(deliver, target, key, event)
                except (OSError, RuntimeError, http.client.HTTPException) as exc:
                    self.logger.warning("ForChat 投递失败：%s", type(exc).__name__)
                    return sdk.AckMessage.STATUS_SYSTEM_EXCEPTION, "ForChat unavailable"
            return sdk.AckMessage.STATUS_OK, "OK"

    client = sdk.DingTalkStreamClient(sdk.Credential(client_id, secret))
    client.register_callback_handler(sdk.ChatbotMessage.TOPIC, InboxHandler())
    client.start_forever()


if __name__ == "__main__":
    main()
