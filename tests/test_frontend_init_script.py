import hashlib
from io import BytesIO
import json
import stat
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest

from forchat import frontend_candidate
from forchat.frontend_candidate import supplemental_plan, validate_plan, verify
from forchat.frontend_init_script import archived_case_init_scripts
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


_PATH = "checks/browser-fixtures/state.js"
_FIXTURE = b"window.__fixtureState = 'original-fixture-marker';\n"
_APP = """<script>
document.write('<main>' + (window.__fixtureState || 'normal') + '</main>');
fetch('https://fixture-outside.invalid/blocked').catch(() => {
  document.querySelector('main').setAttribute('data-outside-blocked','true');
});
</script>"""


def _plan(path=_PATH, payload=_FIXTURE):
    return {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [{
        "id": "loading", "expected": "initial state available before app starts", "ready": "main[data-outside-blocked]",
        "route": "#/calls", "owners": ["owner:page-calls"],
        "init_script": {"path": path, "sha256": hashlib.sha256(payload).hexdigest()},
        "steps": [{"type": "evaluate", "assert": True,
                   "js": "() => document.querySelector('main').textContent.startsWith('original-')"}],
    }]}


@pytest.mark.parametrize("invalid", ["../state.js", "/state.js", "checks/../state.js", "C:/state.js",
                                    "checks\\state.js", "checks//state.js", "checks/state.mjs"])
def test_manifest_rejects_non_candidate_fixture_paths(invalid):
    with pytest.raises(ValueError, match=r"loading.init_script.path"):
        validate_plan(_plan(invalid))


@pytest.mark.parametrize("payload,mode", [(_FIXTURE, stat.S_IFLNK | 0o777), (b"x" * 65537, 0o644),
                                          (b"\xff", 0o644)])
def test_archive_rejects_links_over_limit_and_non_utf8(payload, mode):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        member = ZipInfo(_PATH)
        member.external_attr = mode << 16
        archive.writestr(member, payload)
    with pytest.raises(ValueError, match="初始化脚本"):
        archived_case_init_scripts(data.getvalue(), _plan(payload=payload)["cases"])


def test_frozen_browser_fixture_is_authorized_for_formal_case_and_cached_probe(tmp_path, monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    from forchat.tools.page_layout import _launch
    with sync_api.sync_playwright() as playwright:
        try:
            browser = _launch(playwright)
        except sync_api.Error as exc:
            pytest.skip(f"Chromium is unavailable: {exc}")
        browser.close()

    repo = tmp_path / "repo"
    repo.mkdir()
    fixture = repo / _PATH
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(_FIXTURE)
    for filename in ("package.json", "pnpm-lock.yaml", "tsconfig.json", "vite.config.ts"):
        (repo / filename).write_text("{}", encoding="ascii")
    initialize_snapshot_repository(repo)
    lock_hash = hashlib.sha256((repo / "pnpm-lock.yaml").read_bytes()).hexdigest()
    commit = GitWorktreeFactory.revision(repo)
    builds = []
    run = tmp_path / "run"

    def run_process(argv, cwd, *args, **kwargs):
        if argv[0] == "git":
            # Keep real Git transport; substitute only the app's TypeScript/Vite commands.
            return original_run(argv, cwd, *args, **kwargs)
        if len(argv) > 3 and argv[3] == "../vite_renderer.cjs":
            assert (cwd.parent / "vite_renderer.cjs").is_file()
            builds.append(cwd)
            dest = cwd.parent / "web"
            dest.mkdir()
            (dest / "index.html").write_text(_APP, encoding="utf8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    original_run = frontend_candidate.subproc.run
    monkeypatch.setattr(frontend_candidate.subproc, "run", run_process)
    monkeypatch.setattr(frontend_candidate, "managed_install", lambda *args, **kwargs: None)
    plan = _plan()
    normal = {**plan["cases"][0], "id": "normal", "steps": [{"type": "evaluate", "assert": True,
                "js": "() => document.querySelector('main').textContent === 'normal'"}]}
    del normal["init_script"]
    plan["cases"].append(normal)
    binding = {"plan": plan, "coverage": "page_scope"}
    with pytest.raises(ValueError, match="probe.init_script"):
        supplemental_plan(binding, {"base_case_id": "loading", "init_script": plan["cases"][0]["init_script"]})
    probe = supplemental_plan(binding, {"base_case_id": "loading", "selectors": ["main"]})
    with isolation_scope(ProjectIsolation(network="none")), workspace_scope(repo):
        formal = verify(repo, run, plan, "fixture-verifier", ref=commit, page_owner="owner:page-calls", coverage="page_scope")
        fixture.write_bytes(b"throw new Error('working-copy must not be used');")
        settled = verify(repo, run, probe, "fixture-verifier", ref=commit, page_owner="owner:page-calls",
                         coverage="supplemental", probe_only=True)
        wrong = _plan(payload=b"changed bytes")
        bad = verify(repo, run, wrong, "fixture-verifier", ref=commit, coverage="supplemental", probe_only=True)
        uncommitted = repo / "uncommitted.js"
        uncommitted.write_bytes(_FIXTURE)
        bad_path = verify(repo, run, _plan("uncommitted.js"), "fixture-verifier", ref=commit,
                          coverage="supplemental", probe_only=True)

    assert formal["passed"], formal
    assert settled["passed"], settled
    assert settled["checks"][0]["source"] == "retained_probe_assets" and len(builds) == 1
    assert formal["dependency_lock_sha256"] == settled["dependency_lock_sha256"] == lock_hash
    for receipt in (formal, settled):
        case = next(row for row in receipt["checks"] if row["id"] == "loading")
        assert case["init_script_sha256"] == hashlib.sha256(_FIXTURE).hexdigest() and case["screenshot"]
        assert "original-fixture-marker" not in json.dumps(receipt)
    assert not bad["passed"] and "哈希" in bad["checks"][0]["actual"]
    assert not bad_path["passed"] and "不在候选提交" in bad_path["checks"][0]["actual"]
