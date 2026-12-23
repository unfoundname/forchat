"""Turn a rule's trusted choice and its source material into an ordinary seeded run."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from .primitives.runtime_images import vision_enabled
from .session_attachments import parse_attachments
from .session_store import DOT_SESSION


def _seed_source(root: Path, payload: dict) -> bool:
    source = root / "source"
    source.mkdir()
    raw = payload.get("frames", [])
    if not isinstance(raw, list) or len(raw) > 3:
        raise ValueError("视频最多可以附带三张画面")
    reference = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError("视频画面格式无效")
        seconds, url = item.get("seconds"), item.get("data_url")
        if (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0
                or not isinstance(url, str) or not url.startswith("data:image/jpeg;base64,")):
            raise ValueError("视频画面需要播放时间和 JPEG 图片")
        name = f"frame-{index}.jpg"
        image, = parse_attachments([{"kind": "image", "name": name, "media_type": "image/jpeg",
                                     "data": url.partition(",")[2]}])
        (source / name).write_bytes(image.content)
        reference.append({"seconds": seconds, "path": f"source/{name}"})
    context = {key: value for key, value in payload.items() if key != "frames" and not key.startswith("_")}
    if reference:
        context["frames"] = reference
    (source / "event.json").write_text(json.dumps(context, ensure_ascii=False, indent=2), encoding="utf-8")
    return bool(reference)


def start_automation(manager, sessions, settings, workflow: str | None, goal: str, payload: dict, event_id: str):
    if not re.fullmatch(r"evt-[0-9a-f]+", event_id):
        raise ValueError("无效的触发事件 ID")
    run_id = f"automation-{event_id}"
    if workflow:
        package = manager.workflow_path(workflow)
        if not package:
            raise ValueError("找不到所选工作流")
    else:
        relative = Path("examples/internal_workflows/dot-intake/workflow.json")
        package = Path(__file__).resolve().parents[1] / relative
        if not package.is_file():
            package = Path.cwd() / relative
        sessions.create("你的 Dot", DOT_SESSION, "你的 Dot", personal=True,
                        access_mode=settings.default_access_mode)
    existing = manager.status(run_id)
    if existing is None:
        with TemporaryDirectory(prefix="forchat-trigger-") as folder:
            seed = Path(folder)
            has_frames = _seed_source(seed, payload)
            goal += "\n\n本次来源材料见工作区 source/event.json。"
            if has_frames:
                goal += ("可用 read_image 查看索引中的画面。" if vision_enabled()
                         else "已保存画面文件。本次模型未启用视觉输入，请依据文字和时间点作答。")
            started = manager.start_prepared(package, seed, goal, run_id)
    else:
        started = {"id": run_id, "status": existing["status"]}
    if workflow is None:
        sessions.attach_run(DOT_SESSION, run_id, link_brief=False)
    return started
