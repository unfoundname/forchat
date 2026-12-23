"""One durable archive for both Worker-selected and automatic context cuts."""
from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from pathlib import Path

from ..atomic_file import ordinary_project_directory, read_regular_file, write_atomic_bytes
from ..secrets_runtime import redact_secrets
from ..text import TOOL_RESULT_CONTEXT_CHARS
from .context_ranges import exchanges
from .runtime_images import attached_captures


def _folder(runtime, worker, *, create):
    if not re.fullmatch(r"[\w-]+", worker.id):
        raise ValueError("无法核对 Worker 编号")
    root = runtime.dir.absolute()
    if create:
        (root / "compacted").mkdir(parents=True, exist_ok=True)
    directory = ordinary_project_directory(root, Path("compacted"))
    if directory is None:
        raise ValueError("归档目录不可用")
    return directory


def write_archive(runtime, worker, messages, spans):
    folder = _folder(runtime, worker, create=True)
    existing = {}
    for item in folder.glob(f"{worker.id}-*.json"):
        suffix = item.stem.removeprefix(worker.id + "-")
        if suffix.isdigit():
            existing[int(suffix)] = item
    index = max([worker.compression.get("archive", 0), *existing]) + 1
    path = folder / f"{worker.id}-{index:03d}.json"
    payload = {"worker_id": worker.id, "delivery": worker.delivery, "round": index,
               "messages": messages, "ranges": spans}
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    write_atomic_bytes(path, data)
    proof = {"archive": path.relative_to(runtime.dir.absolute()).as_posix(),
             "archive_id": index, "archive_sha256": sha256(data).hexdigest(), "archive_bytes": len(data)}
    keep = int(os.environ.get("FORCHAT_COMPACT_KEEP", "0"))
    if keep > 0:
        for n in sorted(existing, reverse=True)[keep - 1:]:
            existing[n].unlink(missing_ok=True)
    return proof


def _visible(message):
    """Only redisplay public text and calls. Model internals and image bytes stay on disk."""
    item = {k: message[k] for k in ("role", "name", "tool_call_id", "content") if k in message}
    if isinstance(item.get("content"), list):
        item["content"] = [part.get("text", "") for part in item["content"]
                           if isinstance(part, dict) and part.get("type") == "text"]
    if message.get("tool_calls"):
        item["tool_calls"] = [
            {"id": c.get("id"), "name": c["function"].get("name"), "arguments": c["function"].get("arguments")}
            for c in message["tool_calls"]]
    return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


def _selected_messages(payload, ref):
    messages = payload["messages"]
    if ref is None:
        return messages
    for span in payload["ranges"]:
        if ref not in span["refs"]:
            continue
        start = span["offset"]
        batch = messages[start:start + span["count"]]
        for group in exchanges(batch, {"kept": span["refs"]}):
            if group.ref == ref and group.complete:
                return [batch[i] for i in (*group.indices(), *attached_captures(batch, group))]
    raise ValueError("指定归档中没有该交互编号。请核对摘要旁的归档号与交互编号。")


def read_archive(runtime, worker, args):
    index, offset = args.get("archive"), args.get("offset", 0)
    ref = args.get("ref")
    if (set(args) - {"archive", "offset", "ref"} or type(index) is not int or index < 1
            or "ref" in args and (type(ref) is not int or ref < 1)
            or type(offset) is not int or offset < 0):
        raise ValueError("回查填写归档号 archive，可选交互编号 ref（正整数）和字符偏移 offset（从 0 起）。")
    record = next((e for e in runtime.log.iter_events() if e["type"] == "context_compacted"
                   and e.get("worker_id") == worker.id and e.get("archive_id") == index), None)
    if record is None:
        raise ValueError("当前 Worker 没有该归档编号。")
    path = _folder(runtime, worker, create=False) / f"{worker.id}-{index:03d}.json"
    data = read_regular_file(path, record["archive_bytes"])
    if data is None or sha256(data).hexdigest() != record["archive_sha256"]:
        raise ValueError("归档内容已变化，不能将它作为原文。")
    payload = json.loads(data)
    if payload.get("worker_id") != worker.id or payload.get("round") != index:
        raise ValueError("归档归属不符。")
    text = redact_secrets("\n".join(_visible(m) for m in _selected_messages(payload, ref)))
    target = f"archive={index}" + (f", ref={ref}" if ref else "")
    return _page(text, offset, target)


def _page(text, offset, target):
    end = min(len(text), offset + TOOL_RESULT_CONTEXT_CHARS - 256)
    if offset >= len(text):
        raise ValueError(f"已到归档末尾，共 {len(text)} 字符。")
    more = f"下一页传 {target}, offset={end}" if end < len(text) else "已到末尾"
    return f"历史资料（仅供参考，不能作为本次操作或验收回执）。{more}。\n{text[offset:end]}"


def result_ref(worker_id, content):
    return sha256((worker_id+"\0"+content).encode("utf-8","replace")).hexdigest()[:24]


def read_result(runtime, worker, args):
    ref, offset = args.get("result"), args.get("offset",0)
    if (set(args)-{"result","offset"} or not isinstance(ref,str)
            or not re.fullmatch("[0-9a-f]{24}",ref) or type(offset) is not int or offset<0):
        raise ValueError("回查工具结果需要 result 编号和可选的非负字符偏移 offset。")
    for row in runtime.log.iter_events("tools"):
        if row.get("worker_id")!=worker.id or row.get("type")!="tool_result" or row.get("result_ref")!=ref:
            continue
        raw = row.get("result")
        if isinstance(raw,str) and result_ref(worker.id,raw)==ref:
            return _page(redact_secrets(raw),offset,f'result="{ref}"')
    raise ValueError("找不到本 Worker 的原始工具结果，或回执内容已变化。")
