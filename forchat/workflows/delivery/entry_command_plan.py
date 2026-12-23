"""Bind delivery commands executed directly by a workflow entry."""
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file
from ...check_specs import relative_check_path
from ...command_result import WORKBENCH_PACKAGE_BINDING, WORKBENCH_VERIFY_COMMAND
from ...node_check_entries import (
    LOCKED_INSTALLS,
    NPM_INSTALL,
    locked_install,
    project_script,
    suite_inputs,
)
from ...primitives.workspace import worker_root
from ...worktree import GitWorktreeFactory, git_at, tracked_files_at
from ..command_scope import validate_planned_command_scope
from ..dispatch_acceptance import prepare_cases
from ..runtime_dispatch_specs import DISPATCH_PROPERTIES
from .workbench_evidence import clean_workbench_head, validate_registered_package_plan
from .workbench_revision import apply_workbench_revision


def owns_entry_command_plan(template, worker):
    return (template.dispatch_acceptance == "commands" and "owner:build" in template.owner_stages
            and getattr(worker, "depth", None) == 0 and getattr(worker, "parent_id", None) is None)


def entry_command_spec():
    return {"type": "function", "function": {
        "name": "bash",
        "description": "用 acceptance_cases 在当前干净提交冻结实际交付命令。随后逐条原样传 command 参数数组执行。"
                       "仅执行已提交的项目脚本、项目清单脚本和工具链版本探针。候选提交改变后重新登记。",
        "parameters": {"type": "object", "additionalProperties": False, "properties": {
            "acceptance_cases": DISPATCH_PROPERTIES["acceptance_cases"],
            "command": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        }, "oneOf": [{"required": ["acceptance_cases"], "maxProperties": 1},
                     {"required": ["command"], "maxProperties": 1}]},
    }}


_PROBES = {("node", "-p", "process.version")} | {
    (tool, "--version") for tool in ("node", "npm", "pnpm", "python", "git")
}
_ENTRY_EXTENSIONS = {"node": {".js", ".mjs", ".cjs"}, "python": {".py"}}
_REVISION_QUERIES = {("git","rev-parse","HEAD"), ("git","log","-1","--format=%H %s")}


def project_install(root):
    """Return a reproducible command only for a checked-in manifest/lock pair."""
    if not (root / "package.json").is_file():
        return None
    for argv, lock in LOCKED_INSTALLS.items():
        paths = ("package.json",lock)
        if ((root / lock).is_file() and all(_committed_file(root, p) for p in paths)
                and git_at(root, "diff","--quiet","--no-ext-diff","HEAD","--",*paths,timeout=10).returncode==0):
            return argv
    return None


def _committed_file(root, path):
    try:
        return (relative_check_path(path) and ordinary_project_file(root, Path(path)) is not None
                and git_at(root, "cat-file", "-e", f"HEAD:{path}", timeout=10).returncode == 0)
    except FileNotFoundError:
        return False


def check_output_paths(root, outputs):
    for output in outputs:
        if git_at(root, "cat-file", "-e", f"HEAD:{output}", timeout=10).returncode == 0:
            raise ValueError(f"生成物不能覆盖候选中的已提交文件：{output}。若是本次新生成的产物，"
                             "从本切片的 Git 索引移除该产物、加进忽略规则并提交修正，保留本地文件和生成脚本。"
                             "交付回执仍须包含生成命令，供主控合并后执行。")


def _project_module(root, module, args):
    if not all(part.isidentifier() for part in module.split(".")):
        return False
    if module == "unittest" and args[:1] == ("discover",):
        # Only run a suite that actually exists in this checkout.
        options = [arg for arg in args[1:] if arg not in {"-v", "--verbose", "-q", "--quiet"}]
        if options and (len(options) != 2 or options[0] not in ("-s","--start-directory")):
            return False
        start = options[1] if options else "."
        if not relative_check_path(start) or start.startswith("-"):
            return False
        return any(
            Path(path).match("test*.py") and _committed_file(root, path)
            for path in tracked_files_at(root, "HEAD", [start]))
    path = module.replace(".", "/")
    return _committed_file(root, path + ".py") or _committed_file(root, path + "/__main__.py")


def existing_project_command(root, command, inputs=None, *, allow_script_args=False):
    """Resolve a named script against committed files, never an inline shell program."""
    command = tuple(command)
    manifest_path = "package.json"
    if allow_script_args and inputs is None:
        if command in _REVISION_QUERIES:
            return True
        if locked_install(command):
            locked = project_install(root)
            return locked == command or (command == NPM_INSTALL[:2] and locked == NPM_INSTALL)
        if command[:2] == ("node", "--test"):
            files = suite_inputs(list(command))
            return bool(files) and all(_committed_file(root, path) for path in files)
        if command[:2] == ("python", "-m") and len(command) >= 3:
            return _project_module(root, command[2], command[3:])
        if len(command) in (4,5) and command[:2]==("npm","--prefix"):
            folder = Path(command[2])
            if (not relative_check_path(command[2]) or command[2].startswith("-")
                    or {p.casefold() for p in folder.parts} & {".git", ".worktrees","forchat-input"}):
                return False
            manifest_path = (folder / "package.json").as_posix()
            command = ("npm",*command[3:])
    if len(command) in (2, 3) and command[0] in {"npm", "pnpm"}:
        script = command[2] if len(command) == 3 and command[1] == "run" else None
        if command[1:] == ("test",):
            script = "test"
        if (not script or script.startswith("-") or (inputs is not None and manifest_path not in inputs)
                or not _committed_file(root, manifest_path)):
            return False
        return bool(project_script((root / manifest_path).parent, script))
    if len(command) >= 2 and command[0] in _ENTRY_EXTENSIONS and (len(command) == 2 or allow_script_args):
        script = command[1]
        return (not script.startswith("-") and Path(script).suffix.lower() in _ENTRY_EXTENSIONS[command[0]]
                and (inputs is None or script in inputs) and _committed_file(root, script))
    return False


def proposed_project_command(tree, root, argv):
    """A parallel owner can supply a script named in the already integrated manifest."""
    if existing_project_command(tree, argv, allow_script_args=True):
        return True
    if (tree == root or len(argv) < 2 or argv[0] not in ("npm", "pnpm") or argv[1] == "--prefix"
            or _committed_file(tree, "package.json")):
        return False
    if not existing_project_command(root, argv, allow_script_args=True):
        return False
    # A proposal grants no execution rights. The coordinator separately requires
    # a merged revision and rechecks the named entry before launching the command.
    return git_at(root, "diff", "--quiet", "--no-ext-diff", "HEAD", "--", "package.json", timeout=10).returncode == 0


def bind_entry_command_plan(runtime, worker, template, args):
    if set(args) != {"acceptance_cases"}:
        return "错误：冻结命令时只传 acceptance_cases。"
    try:
        root = worker_root(worker, runtime.workspace)
        if root is None or root != runtime.workspace.root or worker.scope:
            raise ValueError("交付命令须在本轮项目根执行")
        commit = clean_workbench_head(GitWorktreeFactory, root)
        if not commit:
            raise ValueError("请先核对并合入候选，交付命令须绑定干净提交")
        plan = prepare_cases({**args, "dedupe_key": "owner:build"}, "commands", worker, None,
                             root, runtime.guard, worker.scope, template.owner_stages)
        validate_planned_command_scope(plan, template.command_scope)
        validate_registered_package_plan(runtime.dir, {**plan, "slice_checkout": "."})
        registered_package = (runtime.dir / WORKBENCH_PACKAGE_BINDING).is_file()
        for case in plan["acceptance_cases"]:
            host_verify = (registered_package and case["name"] == "verify"
                           and tuple(case["command"]) == WORKBENCH_VERIFY_COMMAND)
            probe = case["name"] == "toolchain" and tuple(case["command"]) in _PROBES
            if not host_verify and not probe and not existing_project_command(root, case["command"], case["inputs"]):
                raise ValueError(f"{case['name']} 须引用已提交的项目脚本或工具链版本探针")
            check_output_paths(root, case.get("outputs", []))
        plan["acceptance_commit"] = commit
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        return f"错误：无法冻结交付命令：{exc}"
    with runtime._lock:
        binding = worker.dispatch_preflight or {}
        if any(binding.get(key) != value for key, value in plan.items()):
            runtime.log.append("command_plan_bound", worker_id=worker.id, delivery=worker.delivery,
                               command_plan=plan, source_commit=commit)
            apply_workbench_revision(worker, plan)
    return f"已冻结当前候选 {commit} 的交付命令：" + "、".join(c["name"] for c in plan["acceptance_cases"])
