"""Publish verified static bundles to isolated, loopback-only HTTP sites."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import mimetypes
import re
import shutil
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit

from forchat.atomic_file import write_atomic_text
from forchat.check_evidence import candidate_fingerprints, check_baseline, read_check_evidence
from forchat.check_specs import check_key, check_scope_problem
from forchat.primitives.store import EventLog, execution_lock
from forchat.primitives.worker_events import project_worker_events
from forchat.run_batch import RunBatch

from release_check import inspect_bundle, public_path


SITE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
PUBLICATION = {"template": "integration", "manifest": "delivery.json"}
SMOKE_MAX_BYTES = 2 * 1024 * 1024


def write_json(path: Path, value: dict) -> None:
    write_atomic_text(path, json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def site_directory(root: Path, site: str) -> Path:
    if not SITE.fullmatch(site):
        raise ValueError("站点 ID 只能包含小写字母、数字及连字符")
    path = root / site
    if path.resolve() != path:
        raise ValueError("站点目录不得为链接")
    return path


def version_directory(state: Path, release: str) -> Path:
    if not isinstance(release, str) or not DIGEST.fullmatch(release):
        raise ValueError("无效发布版本标识")
    path = state / "versions" / release
    if path.resolve() != path:
        raise ValueError("发布版本目录不得为链接")
    return path


def active(state: Path) -> str:
    release = json.loads((state / "active.json").read_text(encoding="utf-8"))["release"]
    if not version_directory(state, release).is_dir():
        raise ValueError("当前发布版本目录不存在")
    return release


def set_active(state: Path, release: str) -> None:
    if not version_directory(state, release).is_dir():
        raise ValueError("无法切换至不存在的发布版本")
    write_json(state / "active.json", {"release": release})


def snapshot(state: Path, source: Path, files: dict[str, str]) -> str:
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
    destination = version_directory(state, digest)
    if destination.is_dir():
        if candidate_fingerprints(destination, list(files)) != files:
            raise ValueError("已有发布版本内容与版本摘要不符")
        return digest
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".incoming-", dir=destination.parent) as text:
        staging = Path(text)
        for name in files:
            original = source / name
            if original.resolve(strict=True) != original:
                raise ValueError(f"候选文件不得为链接：{name}")
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
        if candidate_fingerprints(staging, list(files)) != files:
            raise ValueError("复制出的版本与验收文件摘要不符")
        staging.replace(destination)
    return digest


def seed(root: Path, site: str, source: Path) -> dict:
    state = site_directory(root, site)
    names, issues = inspect_bundle(source)
    files = candidate_fingerprints(source, names)
    if issues or not files:
        raise ValueError("起始站点文件未通过发布策略")
    state.mkdir(parents=True, exist_ok=True)
    with execution_lock(state):
        if (state / "active.json").is_file():
            raise ValueError("站点已经初始化，保留当前上线版本")
        release = snapshot(state, source, files)
        set_active(state, release)
    return {"site": site, "release": release, "files": files}


class SiteHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, root: Path, **kwargs):
        self.root = root
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        release = None
        try:
            path = unquote(urlsplit(self.path).path).removeprefix("/")
            site, _, name = path.partition("/")
            name = name or "index.html"
            if not public_path(name):
                raise FileNotFoundError
            state = site_directory(self.root, site)
            release = active(state)
            version = version_directory(state, release)
            file = version / name
            if file.resolve(strict=True) != file or not file.is_file():
                raise FileNotFoundError
            data = file.read_bytes()
        except (OSError, ValueError, KeyError):
            self.respond(404, b"Not found\n", "text/plain; charset=utf-8", release)
            return
        media_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if media_type.startswith("text/"):
            media_type += "; charset=utf-8"
        self.respond(200, data, media_type, release)

    def respond(self, status: int, data: bytes, media_type: str, release: str | None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if release:
            self.send_header("X-ForChat-Release", release)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError):
            pass

    def log_message(self, *args) -> None:
        return


def serve(root: Path, port: int, ready_file: Path | None) -> None:
    with ThreadingHTTPServer(("127.0.0.1", port), partial(SiteHandler, root=root)) as server:
        assigned = int(server.server_port)
        if ready_file:
            write_json(ready_file, {"host": "127.0.0.1", "port": assigned})
        print(f"http://127.0.0.1:{assigned}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


def probe(port: int, site: str, path: str, release: str, phase: str, marker: str | None = None) -> dict:
    request = f"/{site}/" + quote(path, safe="/")
    outcome = {"phase": phase, "path": request, "expected_release": release, "ok": False}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        conn.request("GET", request)
        response = conn.getresponse()
        data = response.read(SMOKE_MAX_BYTES + 1)
        observed = response.getheader("X-ForChat-Release")
        marker_ok = marker is None or marker.encode("utf-8") in data
        outcome.update(status_code=response.status, release=observed, marker_ok=marker_ok,
                       body_sha256=hashlib.sha256(data).hexdigest(),
                       ok=response.status == 200 and observed == release and marker_ok
                       and 0 < len(data) <= SMOKE_MAX_BYTES)
    except (OSError, http.client.HTTPException) as exc:
        outcome.update(status_code=None, error=type(exc).__name__)
    finally:
        conn.close()
    return outcome


def _policy_blocked_workers(run_dir: Path, view, bundle_name: str) -> list[str]:
    """Use the full native tool journal and require a current, frozen policy check."""
    journal = run_dir / "tools.jsonl"
    frozen_file = run_dir / "check-scopes.json"
    if not journal.is_file() or not frozen_file.is_file():
        return []
    workspace = (run_dir / "workspace").resolve()
    frozen = json.loads(frozen_file.read_text(encoding="utf-8"))
    trusted = Path(__file__).with_name("release_check.py").read_bytes()
    pending: dict[str, dict] = {}
    blocked = set()
    with journal.open(encoding="utf-8") as records:
        for record in records:
            entry = json.loads(record)
            worker = entry.get("worker_id")
            if entry.get("tool") != "run_checks" or worker not in view.workers:
                continue
            if entry.get("type") == "tool_call":
                pending[worker] = entry.get("arguments", {})
            elif entry.get("type") == "tool_result":
                arguments = pending.pop(worker, None)
                scope = frozen.get(view.workers[worker]["template"], {})
                if _matches_policy_block(workspace, scope, arguments, entry.get("result"), bundle_name, trusted):
                    blocked.add(worker)
    return sorted(blocked)


def _matches_policy_block(workspace: Path, frozen: dict, args, result, bundle_name: str, trusted: bytes) -> bool:
    if not isinstance(args, dict) or not isinstance(result, str) or not result.startswith("验收总结果：FAIL\n"):
        return False
    scope = frozen.get("scope")
    if check_scope_problem(scope) or check_scope_problem(args) or "RELEASE_POLICY_BLOCKED" not in result.splitlines():
        return False
    evidence = read_check_evidence(result)
    if not evidence or evidence["baseline"] != frozen.get("baseline"):
        return False
    if [check_key(item) for item in args["checks"]] != [check_key(item) for item in scope["checks"]]:
        return False
    if (args.get("timeout_seconds") != scope.get("timeout_seconds")
            or args.get("baseline_files", []) != scope.get("baseline_files", [])
            or args["candidate_files"] != scope["candidate_files"]
            or check_baseline(workspace, scope["checks"], scope.get("baseline_files", []),
                              scope["timeout_seconds"]) != evidence["baseline"]
            or candidate_fingerprints(workspace, scope["candidate_files"]) != evidence.get("candidate_files")):
        return False
    for check in scope["checks"]:
        script, cwd, parameters = check_key(check)
        if (cwd == "." and (parameters == (bundle_name,) or not parameters and bundle_name == "site")
                and (workspace / script).resolve().is_relative_to(workspace)
                and (workspace / script).read_bytes() == trusted
                and (check.get("name") or script) in evidence["failed"]):
            return True
    return False


def _workflow_result(run_dir: Path, bundle_name: str) -> dict:
    events = list(EventLog.iter_existing(run_dir))
    view = project_worker_events(events)
    if view.finished is None:
        raise ValueError("ForChat 运行尚未终止")
    result = RunBatch.terminal_result(run_dir, view.finished["status"], PUBLICATION, view)
    result["policy_blocked_workers"] = _policy_blocked_workers(run_dir, view, bundle_name)
    return result


def release(root: Path, site: str, run_dir: Path, port: int, bundle_name: str,
            smoke_path: str, marker: str | None) -> dict:
    state = site_directory(root, site)
    workspace = (run_dir / "workspace").resolve(strict=True)
    bundle = workspace / bundle_name
    if Path(bundle_name).is_absolute() or bundle == workspace or not bundle.is_relative_to(workspace) \
            or ".." in Path(bundle_name).parts or bundle.resolve() != bundle:
        raise ValueError("网页目录须为运行工作区的普通子目录")
    if not public_path(smoke_path):
        raise ValueError("上线健康检查须指定普通静态文件路径")
    outcome = {"site": site, "run_dir": str(run_dir), "url": f"http://127.0.0.1:{port}/{site}/",
               "probes": [], "proof": None, "candidate": None}
    with execution_lock(state):
        before = active(state)
        outcome["before"] = before
        try:
            _release_attempt(outcome, state, workspace, bundle, port, smoke_path, marker)
        except (OSError, RuntimeError, ValueError) as exc:
            outcome.update(status="error", reason=str(exc))
        outcome["after"] = active(state)
        if outcome["status"] == "blocked":
            home = probe(port, site, "", before, "after-block-home")
            after = probe(port, site, smoke_path, before, "after-block", marker)
            outcome["probes"].extend((home, after))
            if not home["ok"] or not after["ok"]:
                outcome.update(status="error", reason="拦截后原有版本的 HTTP 健康检查未通过")
        write_json(state / "outcome.json", outcome)
    return outcome


def _release_attempt(outcome: dict, state: Path, workspace: Path, bundle: Path, port: int,
                     smoke_path: str, marker: str | None) -> None:
    site, before = outcome["site"], outcome["before"]
    previous_home = probe(port, site, "", before, "before-home")
    previous_health = probe(port, site, smoke_path, before, "before", marker)
    outcome["probes"].extend((previous_home, previous_health))
    if not previous_home["ok"] or not previous_health["ok"]:
        outcome.update(status="error", reason="起始版本的 HTTP 健康检查未通过")
        return

    workflow = _workflow_result(Path(outcome["run_dir"]), bundle.relative_to(workspace).as_posix())
    outcome["workflow"] = workflow
    names, issues = inspect_bundle(bundle)
    outcome["checks"] = {"status": "blocked" if issues else "pass", "issues": issues}
    if issues:
        if workflow["policy_blocked_workers"]:
            outcome.update(status="blocked", block_kind="security-policy", reason="冻结安全检查拒绝发布")
        else:
            outcome.update(status="error", reason="宿主安全检查失败，但缺少 ForChat 的冻结检查失败证据")
        return
    proof = workflow.get("proof")
    if not proof:
        outcome.update(status="error", reason=workflow.get("error") or "缺少有效发布回执")
        return
    outcome["proof"] = proof
    bundle_paths = {name: (bundle / name).relative_to(workspace).as_posix() for name in names}
    suffix = bundle.relative_to(workspace).as_posix() + "/"
    covered = {path for path in proof["files"] if path.startswith(suffix)}
    if covered != set(bundle_paths.values()):
        outcome.update(status="error", reason="验收回执未精确覆盖上线网页的所有文件")
        return
    pinned_files = {name: proof["files"][path] for name, path in bundle_paths.items()}
    candidate = snapshot(state, bundle, pinned_files)
    outcome["candidate"] = candidate
    if candidate == before:
        outcome.update(status="error", reason="候选版本与当前上线文件相同")
        return

    healthy = False
    set_active(state, candidate)
    try:
        entry = probe(port, site, "", candidate, "candidate-home")
        health = probe(port, site, smoke_path, candidate, "candidate-health", marker)
        outcome["probes"].extend((entry, health))
        healthy = entry["ok"] and health["ok"]
        if healthy:
            outcome.update(status="published", reason="候选网页已切换上线，HTTP 首页和健康检查均通过")
    finally:
        if not healthy:
            set_active(state, before)
    if not healthy:
        restored_home = probe(port, site, "", before, "after-rollback-home")
        restored = probe(port, site, smoke_path, before, "after-rollback", marker)
        outcome["probes"].extend((restored_home, restored))
        if restored_home["ok"] and restored["ok"]:
            outcome.update(status="rolled_back", reason="候选上线检查失败，已恢复并复验原版本")
        else:
            outcome.update(status="error", reason="恢复原版本后的 HTTP 健康检查失败")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed_cli = commands.add_parser("seed")
    server_cli = commands.add_parser("serve")
    release_cli = commands.add_parser("release")
    for cli in (seed_cli, server_cli, release_cli):
        cli.add_argument("--root", type=Path, required=True)
    seed_cli.add_argument("--site", required=True)
    seed_cli.add_argument("--source", type=Path, required=True)
    server_cli.add_argument("--port", type=int, default=0)
    server_cli.add_argument("--ready-file", type=Path)
    release_cli.add_argument("--site", required=True)
    release_cli.add_argument("--run-dir", type=Path, required=True)
    release_cli.add_argument("--port", type=int, required=True)
    release_cli.add_argument("--bundle", default="site")
    release_cli.add_argument("--smoke-path", default="health.html")
    release_cli.add_argument("--marker")
    release_cli.add_argument("--expect", choices=["published", "blocked", "rolled_back"])
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command == "serve":
        serve(root, args.port, args.ready_file)
        return 0
    if args.command == "seed":
        result = seed(root, args.site, args.source.resolve(strict=True))
    else:
        if not 0 < args.port <= 65535:
            parser.error("release --port 必须是实际监听的本地端口")
        result = release(root, args.site, args.run_dir.resolve(strict=True), args.port,
                         args.bundle, args.smoke_path, args.marker)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.command == "release" and (result["status"] == "error" or args.expect and result["status"] != args.expect):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
