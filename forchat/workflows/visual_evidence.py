"""Workflow evidence for pages, previews and interactions."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

from ..atomic_file import ordinary_project_file, read_regular_file
from ..check_evidence import candidate_fingerprints, valid_png
from ..primitives.runtime_images import (
    has_image,
    image_urls,
    validate_image_path,
    vision_image_part,
)
from .dispatch_paths import screenshot_path
from .followup_scope import delivery_images
from .workflow_gates import development_checks


def captured_states(runtime, worker, result):
    binding = worker.dispatch_preflight or {}
    paths = {c["required_image"] for c in binding.get("acceptance_cases", []) if c.get("required_image")}
    if not paths or not runtime.workspace or not result.startswith("{"):
        return {}
    try:
        info = json.loads(result.partition("\n")[0])
    except ValueError:
        return {}
    base = runtime.workspace.root / (binding.get("slice_checkout") or binding.get("tool_directory") or ".")
    names = {base / screenshot_path(binding, path): path for path in paths}
    captures = {}
    for record in [info, *info.get("checkpoints", [])]:
        file, digest = record.get("screenshot"), record.get("sha256")
        if not isinstance(file, str) or Path(file) not in names or not digest:
            continue
        captures[names[Path(file)]] = {"sha256": digest, "pageErrors": info.get("page_error_count"),
                                      **({"after": record["after"]} if "after" in record else {})}
    if not captures:
        return {}
    return {"captured_states": captures, **({"rendered":info["rendered"]} if info.get("rendered") else {})}


def _capture_window(runtime, worker):
    """Repeated checks of identical files and baseline keep the first valid capture window."""
    first = started = previous = None
    captures: dict[str, tuple[dict, dict | None, bool]] = {}
    for event in runtime.log.iter_events():
        if event.get("worker_id") != worker.id or event.get("delivery", 1) != worker.delivery:
            continue
        kind = event["type"]
        if kind == "tool_call" and event.get("tool") == "run_checks":
            started = event["ts"]
        if kind in ("checks_invalidated", "worker_resumed") or kind == "checks_result" and not event.get("passed"):
            first = started = previous = None
            captures.clear()
        if kind == "checks_result" and event.get("passed"):
            receipt = event.get("receipt")
            if first is not None and (not receipt or previous != receipt):
                # A successful local recheck may cover additional files. Treat
                # the old static frames exactly like pre-check captures so the
                # current rendered file set and image digest are both checked.
                workflow = getattr(runtime, "wf", None)
                template = workflow.workers.get(worker.template) if workflow else None
                if receipt and template and development_checks(workflow, template):
                    captures = {name:(record, rendered, False) for name,(record,rendered,_) in captures.items()
                                if rendered and rendered.get("complete")}
                else:
                    captures.clear()
                first = None
            if first is None:
                first = started
            previous = receipt
        if kind == "tool_result" and event.get("operation", event.get("tool")) == "page_interact":
            for name, capture in event.get("captured_states", {}).items():
                captures[name] = (capture, event.get("rendered"), first is not None)
    return first if first is not None else started, captures


def _from_other_checkout(rendered, directory):
    for file in (rendered or {}).get("files", {}):
        path = Path(file)
        if (not path.is_relative_to(directory) or
                any(part.casefold() in {".worktrees", ".."} for part in path.relative_to(directory).parts)):
            return True
    return False


def explain_capture_source(worker, result, captured):
    """Flag a reference-only screenshot at capture time, before handoff or sign-off."""
    binding = worker.dispatch_preflight or {}
    directory = binding.get("slice_checkout") or binding.get("tool_directory") or "."
    rendered = captured["rendered"]
    if _from_other_checkout(rendered, directory):
        field = "reference_only"
        note = ("页面来自其他工作树，这张图只供参考。本轮验收必须打开当前合并目录里的入口。"
                "若是生成式页面，请让原负责人在 delivery_commands 中交回生成命令和 HTML 输出路径，"
                "在整合根执行后用 browser 复测。")
    elif (binding.get("work_id") and (entry := rendered.get("entry"))
          and Path(entry).is_relative_to(directory)):
        field = "delivery_hint"
        page = Path(entry).relative_to(directory).as_posix()
        note = (f"本层实测页面 {page}。若由脚本生成，合并时不会自动复制。"
                "请交回整合目录可执行的生成命令及输出路径，能填 delivery_commands 时直接声明，否则写进交接。")
    else:
        return result
    head, separator, tail = result.partition("\n")
    info = json.loads(head)
    return json.dumps({field:note, **info}, ensure_ascii=False) + separator + tail


def merged_preview_note(runtime, parent, child):
    """Point out a missing local preview as soon as the producer's Git commit lands."""
    source = child.dispatch_preflight or {}
    images = [c["required_image"] for c in source.get("acceptance_cases", []) if c.get("required_image")]
    if not images or not source.get("work_id") or not source.get("slice_checkout"):
        return ""
    _, measured = _capture_window(runtime, child)
    directory = source["slice_checkout"]
    target = runtime.workspace.root / source.get("origin_checkout", ".")
    outputs = {name for item in child.report.delivery_commands if isinstance(item, dict)
               for name in item.get("outputs", [])}
    notes = []
    for image in images:
        if image not in measured:
            continue
        _, rendered, _ = measured[image]
        if (not rendered or not (entry := rendered.get("entry")) or not Path(entry).is_relative_to(directory)
                or _from_other_checkout(rendered, directory)):
            continue
        page = Path(entry).relative_to(directory).as_posix()
        if page in outputs:
            notes.append(f"整合后执行交付命令生成 {page}，再用 browser 打开。")
        elif (target / page).is_file():
            notes.append(f"整合入口 {page} 可用 browser 复测。")
        else:
            remedy = ("若没有其他整合入口，请用 send 让原负责人补交带 outputs 的生成命令。"
                      if runtime.wf.workers[parent.template].coordination_only else "请在本层整合后重新生成页面。")
            notes.append(f"{page} 仅在子工作树中，不能用于整合验收。{remedy}")
    return " ".join(dict.fromkeys(notes))


def _same_render(runtime, worker, rendered, checked, validated):
    if not rendered:
        return checked  # A live URL cannot prove which bytes it served before a check.
    files, entry = rendered.get("files"), rendered.get("entry")
    if not rendered.get("complete") or not files or entry not in files:
        return False
    if not checked:
        receipt = worker.check_receipt
        if not receipt:
            return False
        # A generated local preview need not be a Git input. Its full rendered
        # file set is still re-hashed below, in the owner's own worktree.
        local = development_checks(runtime.wf, runtime.wf.workers.get(worker.template))
        if (not local or entry in receipt.candidates) and receipt.candidates.get(entry) != files[entry]:
            return False
    if id(rendered) not in validated:
        validated[id(rendered)] = candidate_fingerprints(runtime.workspace.root, list(files)) == files
    return validated[id(rendered)]


def preview_entries(runtime, worker):
    """Offer the reviewer real entry points, never another worker's image as its proof."""
    binding = worker.dispatch_preflight or {}
    parent = runtime.workers.get(worker.parent_id)
    if not parent or not binding.get("review_candidate") or not runtime.workspace:
        return {}
    names = {c["required_image"]: c["name"] for c in binding.get("acceptance_cases", []) if c.get("required_image")}
    if not names:
        return {}
    _, measured = _capture_window(runtime, parent)
    directory = binding.get("tool_directory") or "."
    validated: dict[int, bool] = {}
    entries: dict[str, str] = {}
    for image, name in names.items():
        if image not in measured:
            continue
        capture, rendered, checked = measured[image]
        if (rendered and not capture.get("pageErrors") and not _from_other_checkout(rendered, directory)
                and _same_render(runtime, parent, rendered, checked, validated)):
            entries[name] = Path(rendered["entry"]).relative_to(directory).as_posix()
    return entries


def preview_note(runtime, worker, images):
    """Suggest a path in the merged project without probing unrelated checkouts."""
    if not images:
        return ""
    if entries := preview_entries(runtime, worker):
        return ("\n主控实测的页面入口如下。亲自用 browser 传 path 打开并按状态取证，不需要找别人的截图。\n"
                + json.dumps(entries, ensure_ascii=False))
    binding = worker.dispatch_preflight or {}
    directory = binding.get("slice_checkout") or binding.get("tool_directory") or "."
    pages = [Path(name).relative_to(directory).as_posix() for name in (worker.check_scope or {}).get("candidate_files", [])
             if Path(name).suffix.lower() in (".html", ".htm") and Path(name).is_relative_to(directory)
             and ".worktrees" not in Path(name).relative_to(directory).parts]
    if pages:
        return "\n本工作树内的候选页面：" + "、".join(pages[:12]) + "。用 browser 的 path 直接打开。"
    return ("\n在当前工作树实测产品入口。生成式预览要在合入后从当前版本生成，"
            "可让原负责人交回带 outputs 的预览生成命令。不能借用子工作树的页面或截图。")


def required_image_problem(runtime, worker, captures=None):
    """Check fresh local screenshots against the actual images sent to this worker."""
    binding = getattr(worker, "dispatch_preflight", None) or {}
    images = delivery_images(worker)
    if not images:
        return None
    messages = runtime._live_messages.get(worker.id, ())
    received = {url for message in messages if has_image(message) for url in image_urls(message)}
    if not received:
        return "当前上下文缺少已验截图。请先读图，在下一轮报告；模型无法看图时交回 FAIL。"
    latest, measured = _capture_window(runtime, worker)
    workflow = getattr(runtime, "wf", None)
    require_capture = workflow and workflow.workers[workflow.entry].require_acceptance_plan
    if latest is None or not runtime.workspace:
        return "缺少本轮候选的检查记录。"
    directory = binding.get("slice_checkout") or binding.get("tool_directory") or "."
    base = runtime.workspace.root / directory
    missing: list[str] = []
    unread: list[str] = []
    validated: dict[int, bool] = {}
    for relative in images:
        try:
            validate_image_path(relative)
            path = ordinary_project_file(base, Path(screenshot_path(binding, relative)))
            if not path or not require_capture and path.stat().st_mtime < latest:
                missing.append(relative)
                continue
            data = read_regular_file(path, 32 * 1024 * 1024)
            if not data or not valid_png(io.BytesIO(data)):
                return f"无法核验 PNG 截图：{relative}"
            if require_capture and workflow is not None:
                record, rendered, checked = measured.get(relative, ({}, None, False))
                if (getattr(workflow.workers[workflow.entry], "coordination_only", False)
                        and _from_other_checkout(rendered, directory)):
                    return (f"截图 {relative} 打开了其他工作树的文件。请在自己的当前候选实测。"
                            "整合预览缺失时，让实现负责人交回生成预览的交付命令，在合入后生成页面。")
                if (record.get("sha256") != hashlib.sha256(data).hexdigest()
                        or not _same_render(runtime, worker, rendered, checked, validated)):
                    missing.append(relative)
                    continue
                if record.get("pageErrors") != 0:
                    return f"实测存在页面异常：{relative}。核对页面异常并重新实测该状态。"
            expected = vision_image_part("image/png", data, preview_edge=1280)["image_url"]["url"]
        except (OSError, ValueError, RuntimeError):
            missing.append(relative)
            continue
        if expected not in received:
            unread.append(relative)
        elif captures is not None:
            captures.append((relative, data))
    problems = []
    if missing:
        names = [c["name"] for c in binding.get("acceptance_cases", []) if c.get("required_image") in missing]
        problems.append("以下截图缺失或版本不符，请本人在当前候选用 browser 取图，checkpoints 直接填验收项原名，无需序号："
                        + "、".join(names) + "。宿主会保存到 " + "、".join(missing))
    if unread:
        problems.append("以下当前截图请用 read 查看：" + "、".join(unread))
    if problems:
        return "。".join(problems) + "。收到图像后在下一轮判断，已通过的检查无需重跑。"
    return None
