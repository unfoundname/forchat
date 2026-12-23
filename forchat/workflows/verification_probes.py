"""Pin Worker-local checks for an existing candidate and authenticate later corrections."""
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from ..atomic_file import ordinary_project_file, read_regular_file
from ..check_evidence import (
    candidate_fingerprints,
    check_baseline_identity,
    file_fingerprints,
    required_check_key,
)
from ..check_specs import check_scope_arguments
from ..primitives.check_receipt import published_check_receipt_view
from .dispatch_paths import registered_slice
from .verification_output import private_evidence, publish_evidence


@dataclass(frozen=True)
class _Probe:
    script: str
    local: str
    args: tuple
    digest: str
    worker: str
    delivery: int

    def read(self, project):
        path = ordinary_project_file(project, Path(self.script))
        data = read_regular_file(path, 2_000_000) if path else None
        if not data or sha256(data).hexdigest() != self.digest:
            raise ValueError(f"临时检查 {self.script} 与交付回执不一致")
        return data


def _published_probes(runtime, owner, head):
    """Only a direct, successful, current handoff can make a private check executable."""
    project, factory = runtime.workspace.root, runtime.worktree_factory
    for child in list(runtime.workers.values()):
        binding = child.dispatch_preflight or {}
        checkout = binding.get("slice_checkout")
        if (not checkout or child.parent_id != owner.id or child.id in runtime._followups
                or child.status != "done" or not child.report or child.report.verdict != "PASS"
                or binding.get("slice_base") != head or child.report.source_commit != head
                or binding.get("origin_checkout") != "." or not binding.get("work_id")):
            continue
        tree = registered_slice(factory, project, checkout)
        if tree.parent != factory.target_root or factory.position(tree) != [head, binding["slice_branch"]]:
            continue
        receipt = published_check_receipt_view(child)
        if not receipt:
            continue
        artifacts = {Path(name) for name in child.report.artifacts}
        for item in receipt["checks"]:
            script, cwd, args = required_check_key(item)
            if cwd != checkout or not Path(script).is_relative_to(checkout):
                continue
            relative = Path(script).relative_to(checkout)
            if private_evidence(relative) and (relative in artifacts or Path(script) in artifacts):
                if digest := receipt["candidate_files"].get(script):
                    yield _Probe(script, relative.as_posix(), args, digest, child.id, child.delivery)


def bind_probes(runtime, owner, scope, head, probes):
    """A read-only repeat may execute the very probe a direct child just verified.

    Never grant arbitrary untracked scripts, a different argv, or a child's
    working directory. The parent and reviewer both run against the root.
    """
    if not any(".worktrees" in Path(c["script"]).parts or private_evidence(c["script"]) for c in scope["checks"]):
        return scope
    project = runtime.workspace.root
    published = list(_published_probes(runtime, owner, head))
    checks: list[dict] = []
    scripts: set[str] = set()
    for item in scope["checks"]:
        script, cwd, args = required_check_key(item)
        matches = [p for p in published if script in (p.script, p.local) and args == p.args]
        if not matches and ".worktrees" not in Path(script).parts:
            checks.append(item)
            continue
        if len(matches) != 1 or cwd != ".":
            options = [{"script":p.script,"args":list(p.args)} for p in published if script in (p.script,p.local)]
            if options:
                raise ValueError("整合核验须在项目根使用自测时的参数。可直接复用的回执入口为 "
                                 + json.dumps(options,ensure_ascii=False)[:1200]
                                 + "。需要其他参数时让原负责人先补充相应自测。")
            if runtime.worktree_factory.revision(project) != head:
                raise ValueError("产品已发生合并，临时脚本只适用于同版只读复验。请让对应负责人把需要的整合检查"
                                 "作为正式测试提交并合入，再用项目相对路径执行。重复交回临时回执不会改变版本。")
            raise ValueError(f"临时检查 {script} 须由同版直属负责人在本树自测，列入候选和交付物。")
        selected = matches[0]
        path = selected.script
        if script != path:
            data = selected.read(project)
            copy = ordinary_project_file(project, Path(script))
            if not copy or read_regular_file(copy, len(data)) != data:
                raise ValueError(f"临时脚本副本与回执不符。请直接使用已核验的 {path}")
        probes[path] = selected
        checks.append({**item, "script":path})
        scripts.update((script, path))
    # The exact probe bytes remain bound in the check baseline, not in the
    # published product. Never remove arbitrary files from candidate_files.
    files = [f for f in scope["candidate_files"] if Path(f).as_posix() not in scripts]
    if not files:
        raise ValueError("临时检查脚本由检查基准锁定，candidate_files 还须有整合目录中的实际候选。")
    return {**scope, "checks":checks, "candidate_files":files}


def pin_probes(runtime, owner, scope, probes):
    if not probes:
        return {}
    project = runtime.workspace.root
    captured = [(name, probe.read(project)) for name, probe in probes.items()]
    publish_evidence(runtime, owner, captured)
    prior = (owner.dispatch_preflight or {}).get("probe_inputs", {})
    records = {name:{"worker":p.worker, "delivery":p.delivery, "sha256":p.digest}
               for name,p in probes.items()}
    return {"probe_inputs": {**prior, **records},
            "probe_candidates":candidate_fingerprints(project, scope["candidate_files"])}


def corrected_probes(runtime, owner, scope, head):
    """Permit a signed correction of a failed test, never of the product or another check."""
    binding = owner.dispatch_preflight or {}
    prior = binding.get("probe_inputs")
    if not prior or binding.get("integration_base") != head:
        return {}
    project = runtime.workspace.root
    frozen = check_scope_arguments(scope)
    entries = frozen["checks"]
    paths = [c["script"] for c in entries] + frozen["baseline_files"]
    files = file_fingerprints(project, paths)
    recorded = {name:value["sha256"] for name,value in prior.items()}
    if not files or not recorded.keys() <= files.keys():
        raise ValueError("复验的原检查文件缺失")
    before = check_baseline_identity(entries, {**files, **recorded}, frozen["timeout_seconds"])
    if before != binding["check_scope_baseline"]:
        raise ValueError("原检查或参考文件已变化，不能仅修订临时检查")
    candidates = binding.get("probe_candidates")
    if not candidates or candidate_fingerprints(project, scope["candidate_files"]) != candidates:
        raise ValueError("原候选文件已变化，不能沿用旧版检查")
    results = runtime.log.query(type="checks_result", worker_id=owner.id)
    last = results[-1] if results else {}
    failed = set(last.get("failed_checks", []))
    if last.get("delivery",1) != owner.delivery or last.get("passed") is not False or not failed:
        raise ValueError("只能修订本轮实际执行失败的检查")
    published = {(p.script,p.args):p for p in _published_probes(runtime, owner, head)}
    changed = {}
    for item in entries:
        path, cwd, args = required_check_key(item)
        if path not in recorded or files[path] == recorded[path]:
            continue
        probe = published.get((path,args))
        if ((item.get("name") or path) not in failed or cwd != "." or not probe
                or probe.digest != files[path] or probe.worker != prior[path]["worker"]
                or probe.delivery <= prior[path]["delivery"]):
            raise ValueError(f"修正后的临时检查须由原负责人按相同参数重新自测并交回新回执：{path}")
        changed[path] = probe
    if not changed:
        raise ValueError("没有可核对的临时检查修正")
    return changed
