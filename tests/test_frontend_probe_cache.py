import hashlib
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from forchat import frontend_candidate
from forchat.frontend_probe_cache import load_preview, preview_identity, publish_preview


def _archive(with_lock=True):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("package.json", "{}")
        archive.writestr("vite.config.ts", "")
        archive.writestr("tsconfig.json", "{}")
        if with_lock:
            archive.writestr("pnpm-lock.yaml", "fixed")
    return buffer.getvalue()


def test_preview_cache_rejects_unlocked_and_corrupted_assets(tmp_path):
    source = _archive()
    recipe = {"vite_config": "vite.config.ts"}
    identity = preview_identity(source, recipe, "build-one", hashlib.sha256(source).hexdigest())
    assert identity != preview_identity(source, recipe, "build-two", hashlib.sha256(source).hexdigest())
    assert preview_identity(_archive(with_lock=False), recipe, "build-one", "different") is None
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("frozen renderer", encoding="utf8")
    publish_preview(tmp_path, identity, dist, "unrelated-lock")
    assert load_preview(tmp_path, identity) is None
    publish_preview(tmp_path, identity, dist, identity[1]["dependency_lock_sha256"])
    saved, _ = load_preview(tmp_path, identity)
    assert (saved / "index.html").read_text(encoding="utf8") == "frozen renderer"
    (saved / "index.html").write_text("different", encoding="utf8")
    assert load_preview(tmp_path, identity) is None


def test_probe_reuses_assets_but_executes_actions_and_formal_build_again(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    run_dir = tmp_path / "run"
    archive = _archive()
    commit = "a" * 40
    calls = []

    def git_at(path, *args, **kwargs):
        if args[0] == "archive":
            (path / args[3]).write_bytes(archive)
        return SimpleNamespace(returncode=0, stdout=commit, stderr="")

    def command(argv, src, timeout):
        if "-p" not in argv:
            calls.append("build")
            dist = src.parent / "web"
            dist.mkdir()
            (dist / "index.html").write_text("compiled renderer", encoding="utf8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def browser(dist, cases, output, rows, *, keep_route=False):
        assert (dist / "index.html").read_text(encoding="utf8") == "compiled renderer"
        calls.append(("browser", keep_route, cases[0]["viewport"]))
        rows.extend({"id": case["id"], "passed": True} for case in cases)

    monkeypatch.setattr(frontend_candidate, "git_at", git_at)
    monkeypatch.setattr(frontend_candidate, "managed_install", lambda *a, **k: calls.append("install"))
    monkeypatch.setattr(frontend_candidate.subproc, "run", command)
    monkeypatch.setattr("forchat.frontend_candidate_browser.verify_pages", browser)
    case = {"id": "open", "ready": "main", "expected": "renders", "viewport": [900, 640],
            "steps": [{"type": "evaluate", "js": "() => true", "assert": True}]}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    first = frontend_candidate.verify(repo, run_dir, plan, "verifier", coverage="supplemental", probe_only=True)
    case["viewport"] = [1000, 680]
    second = frontend_candidate.verify(repo, run_dir, plan, "verifier", coverage="supplemental", probe_only=True)
    official = frontend_candidate.verify(repo, run_dir, plan, "verifier")
    assert first["passed"] and second["passed"] and official["passed"]
    assert second["checks"][0]["source"] == "retained_probe_assets"
    assert first["file"] != second["file"]
    assert calls == ["install", "build", ("browser", True, [900, 640]), ("browser", True, [1000, 680]),
                     "install", "build", ("browser", False, [1000, 680])]
