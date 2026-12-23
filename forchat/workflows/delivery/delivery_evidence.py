"""Bind observed files and directory membership to one delivery."""
import json
from dataclasses import dataclass, field

from ...check_evidence import file_fingerprints, read_check_evidence
from ...check_specs import prepare_check_scope
from ...command_result import shell_receipt
from ...input_snapshot import output_tree
from ..command_scope import ScopedCommand
from .delivery_offers import check_commands


@dataclass(frozen=True)
class DeliveryEvidence:
    commit: str = ""
    commands: tuple[ScopedCommand, ...] = ()
    pending: str = ""
    work_pending: bool = False
    checkable: tuple[tuple[str, ...], ...] = ()
    output_proofs: dict[str, str] = field(default_factory=dict)
    reusable: dict[tuple[str,...], ScopedCommand] = field(default_factory=dict)

    outstanding: tuple[str, ...] = ()
    origins: dict[tuple[str, ...], str] = field(default_factory=dict)
    producers_pending: tuple[ScopedCommand, ...] = ()
    records_pending: dict[tuple[str, ...], dict] = field(default_factory=dict)
    seed: bool = False
    project_entry: bool = False
    directories: dict[str, list[str]] = field(default_factory=dict)

    def _expanded(self, paths):
        for name in paths:
            yield from self.directories.get(name, (name,))

    def reusable_command(self, root, argv):
        key = tuple(argv)
        cached = self.reusable.get(key)
        if cached and self.directories:
            entry = next(c for c in self.commands if c.argv == key)
            if self.output_problem(root, entry):
                return None
        return cached

    def output_problem(self, root, entry, observed=None):
        """Validate every companion from the same build, even for a partial check."""
        for folder in entry.outputs:
            if folder not in self.directories:
                continue
            try:
                files = output_tree(root, folder)
            except (ValueError, RuntimeError, OSError) as exc:
                return f"交付目录 {folder} 无法核验（{exc}），请重新构建或更正输出。"
            if set(files) != set(self.directories[folder]):
                return f"交付目录 {folder} 文件清单变化，请复验实际输出。"
            if not files.items() <= self.output_proofs.items():
                return f"交付目录 {folder} 文件内容已变化，请复验实际输出。"
        for name in self._expanded(entry.outputs):
            recorded = self.output_proofs.get(name)
            current = file_fingerprints(root, [name]) if observed is None else observed
            actual = (current or {}).get(name)
            if not recorded or recorded != actual:
                command = json.dumps(entry.argv, ensure_ascii=False)
                return (f"交付文件 {name} 缺失或内容已变化。提交 {self.commit}，"
                        f"回执 {recorded or '无本版回执'}，当前 {actual or '文件不可读'}。"
                        f"请用 bash 执行 {command}，再复验当前候选。")
        return ""

    def candidate_problem(self, root, *, result=None, scope=None):
        """Compare host-observed files with the build, both before and at check execution."""
        observed = None
        if result is not None:
            if not result.startswith("验收总结果：PASS"):
                return ""
            observed = (read_check_evidence(result) or {}).get("candidate_files") or {}
        for entry in self.commands:
            # A declared read-only verification command can provide its first
            # observation inside the full check. It has no earlier build proof.
            if entry.argv in self.checkable:
                continue
            if scope is not None and not set(self._expanded(entry.outputs)).intersection(
                    self._expanded(scope.get("candidate_files", ()))):
                continue
            if issue := self.output_problem(root, entry, observed):
                return issue
        return ""

    def covered_by(self, worker, args, root):
        if not self.checkable or not isinstance(args, dict):
            return False
        try:
            scope = prepare_check_scope(args.get("check_scope", worker.check_scope), root)
            return bool(isinstance(scope, dict) and isinstance(scope.get("checks"), list)
                        and set(self.checkable) <= set(check_commands(scope["checks"])))
        except (OSError, ValueError, RuntimeError):
            return False

    def with_output_candidates(self, args):
        scope = args.get("check_scope") if isinstance(args, dict) else None
        paths = scope.get("candidate_files") if isinstance(scope, dict) else None
        if not isinstance(scope, dict) or not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            return args
        candidates = dict.fromkeys(self._expanded(paths))
        for entry in self.commands:
            candidates.update(dict.fromkeys(self._expanded(entry.outputs)))
        return {**args, "check_scope": {**scope, "candidate_files": list(candidates)}}

    def include_late_outputs(self, runtime, worker, scope, baseline):
        """A repaired build can add outputs after the initial scope was frozen."""
        expanded = self.with_output_candidates({"check_scope": scope})["check_scope"]
        if expanded == scope:
            return scope
        from ..check_binding import bind_updated_scope

        previous = worker.dispatch_preflight
        extra = [p for p in expanded["candidate_files"] if p not in scope["candidate_files"]]
        additions = [*previous.get("additional_outputs", []), *extra]
        bind_updated_scope(runtime, worker, runtime.workspace.root, expanded, previous["acceptance_cases"],
                           reason="delivery_outputs_added", expected_baseline=baseline,
                           binding_updates={"additional_outputs": additions})
        return worker.check_scope

    def receipt(self, args, result, observed):
        execution = shell_receipt(args["command"], {"result": result})
        declared = args.get("observe_outputs", [])
        items = (observed or {}).get("outputs", {})
        files, directories, missing = {}, {}, []
        for path in declared:
            item = items.get(path, {})
            if item.get("state") == "file" and item.get("sha256"):
                files[path] = item["sha256"]
            elif item.get("state") == "directory" and item.get("files"):
                directories[path] = sorted(item["files"])
                files.update(item["files"])
            else:
                missing.append(path)
        return {"commit": self.commit, "argv": args["command"],
                "exit_code": execution["exitCode"] if execution else None, "outputs": files,
                "missing": sorted(set(missing)),
                **({"directories": directories, "declared_outputs": declared} if directories else {})}
