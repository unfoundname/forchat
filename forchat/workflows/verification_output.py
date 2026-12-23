"""Give each formal invocation its own scratch directory beside the Worker's screenshots."""
import json
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4

from ..atomic_file import native_path, ordinary_project_directory
from ..check_specs import relative_check_path
from ..primitives.workspace import worker_root
from ..process_environment import has_launch_environment, parallel_check_index, process_environment
from ..worktree import tracked_changes
from .workflow_gates import deferred_acceptance


def private_evidence(path):
    """Worker-local observations are not product files passed up through Git."""
    return Path(path).parts[:1] in ((".screenshots",), (".evidence",))


def publish_evidence(runtime, worker, captures):
    for relative, data in captures:
        digest = sha256(data).hexdigest()
        name = Path(relative).name
        filename = "evidence-" + digest[:20] + "-" + name[-75:]
        path = runtime.log.artifact(filename, data, preserve_versions=True)
        runtime.log.append("worker_artifact_written", worker_id=worker.id, delivery=worker.delivery,
                           name=name, path=path, sha256=digest, evidence_for=relative)


def tracked_input_problem(root):
    try:
        paths = tracked_changes(root)
    except (OSError, RuntimeError, SubprocessError):
        paths = None
    if paths is None:
        return "暂时无法核对整合目录的 Git 状态。"
    if not paths:
        return ""
    names = json.dumps(paths[:16], ensure_ascii=False)[:1300]
    return (f"整合目录存在未提交的源码修改或记录变动，涉及 {len(paths)} 个文件 {names}。"
            "请先核对这些改动。若是检查输出，让原负责人在自己工作树把生成记录改写到 "
            "FORCHAT_EVIDENCE_DIR，保留现有改动，不要反复重跑或重置整合根。")


def verify_clean_result(runtime, worker, result):
    if (not result.startswith("验收总结果：PASS") or not deferred_acceptance(runtime.wf)
            or not runtime.worktree_factory or not runtime.workspace):
        return result
    template = runtime.wf.workers[worker.template]
    if template.coordination_only or template.dispatch_acceptance == "review":
        if problem := tracked_input_problem(runtime.workspace.root):
            return "验收总结果：FAIL\n脚本通过，但无法签收。" + problem
    return result


def _prepare_directory(root: Path, relative: Path) -> Path:
    """Never traverse a link supplied by a project when creating an evidence directory."""
    if not relative_check_path(relative.as_posix()):
        raise OSError("无效的验收记录路径")
    for part in (*reversed(relative.parents), relative):
        if part != Path("."):
            (root / part).mkdir(exist_ok=True)
        if ordinary_project_directory(root, part) is None:
            raise OSError("验收记录目录不可经过链接")
    return root / relative


@contextmanager
def verification_output(runtime, worker, operation, execution):
    """Leave ordinary development shells and explicitly bound runners alone."""
    if (not deferred_acceptance(runtime.wf) or not runtime.workspace or has_launch_environment()
            or operation != "run_checks" and not runtime.wf.workers[worker.template].coordination_only):
        yield
        return
    binding = worker.dispatch_preflight or {}
    checkout = Path(binding.get("slice_checkout") or binding.get("tool_directory") or ".")
    root = worker_root(worker, runtime.workspace)
    native_root = Path(native_path(root))
    folder = Path(".screenshots") / worker.id / "checks" / f"{worker.delivery}-{uuid4().hex[:12]}"
    relative = checkout / folder

    def environment(cwd, timeout):
        index = parallel_check_index.get()
        target = relative if index is None else relative / f"check-{index}"
        directory = _prepare_directory(native_root, target)
        # Preserve conventional paths for ordinary shells. Leave room for
        # the script's own file names on nested Windows checkouts.
        location = root / target
        value = location if len(str(location).encode("utf-16-le")) < 420 else directory
        return nullcontext({"FORCHAT_EVIDENCE_DIR": str(value)})

    with process_environment(environment):
        yield
    try:
        if directory := ordinary_project_directory(native_root, relative):
            if any(directory.iterdir()):
                execution["verification_directory"] = folder.as_posix()
                # A pre-existing project may have no .screenshots ignore rule.
                # Confine it to this host-generated, per-invocation directory.
                with (directory / ".gitignore").open("x", encoding="ascii") as ignore:
                    ignore.write("*\n")
            else:
                directory.rmdir()
    except OSError:
        pass
