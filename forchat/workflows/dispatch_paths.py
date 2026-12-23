"""Generate project-relative dispatch paths once, before admission and scope checks."""
from copy import deepcopy
from hashlib import sha256
from os.path import normpath
from pathlib import Path, PureWindowsPath

from ..atomic_file import native_path
from ..check_evidence import candidate_fingerprints
from ..check_specs import relative_check_path
from .dispatch_inventory import shared_inputs


def path_refusal_hint(args, project, directory):
    for field in ("path", "cwd"):
        value = args.get(field)
        if not isinstance(value, str):
            continue
        path = PureWindowsPath(value)
        if (path.is_absolute() and len(path.parts) > 1 and path.parts[1] in {".worktrees", ".forchat-sandbox-tmp"}
                and ".." not in path.parts):
            relative = Path(*path.parts[1:])
            if project and (project / relative).resolve().is_relative_to(project) and (project / relative).exists():
                return f" 若该路径来自子进程的临时盘符，项目内可核对的对应位置：{(project / relative).as_posix()}。"
    return f" 本次派单的默认目录：{directory or '.'}。"


def screenshot_path(binding, value):
    """Keep the logical acceptance path stable even when two roles share one checkout."""
    owner = binding.get("screenshot_owner")
    if not owner or not relative_check_path(value):
        return value
    path = Path(value)
    if path.parts[:1] != (".screenshots",) or path.parts[1:2] == (owner,):
        return value
    return (Path(".screenshots") / owner / path.relative_to(".screenshots")).as_posix()


CHECKPOINT_NUMBERING = "仅中途取图需要序号。本次从 0 重新计数，不累计上次动作。0 是操作前，最后一帧可写 final。"


def checkpoint_spec(names=()):
    """Use the same public forms for ad hoc screenshots and assigned criteria."""
    label = {"type":"string", "minLength":1}
    step = {"anyOf":[{"type":"integer","minimum":0},{"type":"string","enum":["final"]}]}
    mapping = {"type":"object","minProperties":1,"additionalProperties":step}
    if names:
        mapping["properties"] = {key:step for key in names}
    target = "验收项原名，其他名称仅供自查" if names else "截图名"
    return {
        "description": f"可省略，操作结束自动截图。要留证就直接填{target}，同一帧也可填名称数组。"
                       "分步截图用名称到序号的映射。" + CHECKPOINT_NUMBERING,
        "anyOf":[label, {"type":"array","items":label,"minItems":1,"uniqueItems":True}, mapping],
    }


def checkpoint_map(value):
    """Keep final captures symbolic until the browser has validated the actions."""
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list):
        if value and all(isinstance(item, dict) and "n" in item and set(item) <= {"n", "final"}
                         and type(item["n"]) is int and item["n"] >= 0
                         and type(item.get("final", False)) is bool for item in value):
            # Anonymous frames are private snapshots only. They never stand in
            # for one of the named, assigned acceptance states.
            mapped = {f"frame-{item['n']}": "final" if item.get("final") else item["n"] for item in value}
            if len(mapped) != len(value):
                raise ValueError("同一张图不能绑定两次")
            return mapped
        if not all(isinstance(label,str) and label.strip() for label in value):
            raise ValueError("截图名需要非空字符串")
        if len(set(value)) != len(value):
            raise ValueError("同一张图不能绑定两次")
        value = dict.fromkeys(value, "final")
    if not isinstance(value, dict) or not value or not all(isinstance(k,str) and k.strip() for k in value):
        raise ValueError("checkpoints 请填截图名、名称数组或中间画面的动作序号映射")
    if (all(v == "final" or v.isdecimal() for v in value)
            and all(isinstance(s, str) and s.strip() and not s.isdecimal() and s != "final" for s in value.values())):
        if len(set(value.values())) != len(value):
            raise ValueError("同一张图不能绑定两次")
        return {name: int(step) if step.isdecimal() else step for step, name in value.items()}
    if any(isinstance(step, str) and step != "final" for step in value.values()):
        raise ValueError(CHECKPOINT_NUMBERING)
    return value


def checkpoint_path(key, step, actions, output, motion):
    # Only labels get generated names. File paths must pass the normal path policy.
    if (not isinstance(key, str) or not key.strip() or key in {".", ".."} or Path(key).suffix
            or any(c in key for c in ("/", "\\", ":", "@@")) or any(ord(c) < 32 for c in key)):
        return key
    if output and (step == "final" or motion is None and isinstance(actions, list) and step == len(actions)):
        return output
    label = "".join(ch if ch.isalnum() else "-" for ch in key)[:32].strip("-")
    return f".screenshots/{label or 'step'}-{sha256(key.encode()).hexdigest()[:10]}.png"


def _read_location(binding, name, args, project, factory):
    value = args.get("path")
    if not relative_check_path(value) or ":" in value or "\x00" in value:
        return args
    path = Path(value)
    if not path.parts:
        return args
    if pinned := binding.get("review_candidate"):
        # After integration a producer's temporary path may no longer exist.
        # Only a single, still byte-identical review input can replace it.
        if path.parts[0] == ".worktrees" or (path.parent == Path(".") and not (project / path).exists()):
            matches = {p: digest for p, digest in pinned.items() if Path(p).name == path.name
                       and ".worktrees" not in Path(p).parts}
            if len(matches) == 1 and candidate_fingerprints(project, list(matches)) == matches:
                return {**args, "path": next(iter(matches))}
    if (name == "read_image" and factory and len(path.parts) >= 3 and path.parts[1] == ".screenshots"
            and ".worktrees" not in path.parts and getattr(factory, "repo", None) == project
            and not (project / path).exists()):
        tree = factory.target_root / path.parts[0]
        target = factory.target_root / path
        try:
            if Path(native_path(target)).is_file() and target.resolve() == target and tree.is_relative_to(project):
                factory.validate_bound(tree.name, tree)
                return {**args, "path": target.relative_to(project).as_posix()}
        except (ValueError, RuntimeError, OSError):
            pass
    return args


def empty_dispatch_search(factory, args):
    # Before the first spawn the logical collection exists but Git hasn't created its directory.
    root = getattr(factory, "target_root", None)
    value = args.get("path")
    return (root is not None and isinstance(value, str) and (factory.repo / value) == root
            and root.is_relative_to(factory.repo) and root.resolve() == root and not root.exists()
            and isinstance(args.get("pattern"), str))


CURRENT_BRIEF = "forchat-input/brief.json"


def handoff_briefs(factory):
    return [path for path, _ in getattr(factory, "handoff_files", ())
            if path.startswith("forchat-input/") and path.endswith("/brief.json")]


def worker_tool_paths(binding, name, args, *, shell_dir=None, project=None, factory=None):
    """Translate Worker-relative file arguments once, before the policy check."""
    directory = binding.get("slice_checkout") or binding.get("tool_directory")
    value = args.get("path") if isinstance(args, dict) else None
    if (name == "read" and isinstance(value, str) and project
            and (value == CURRENT_BRIEF or Path(normpath(project / (directory or ".") / value)) == project / CURRENT_BRIEF)
            and getattr(factory, "repo", None) == project and (briefs := handoff_briefs(factory))):
        if len(briefs) != 1 or not factory.verified_handoff(Path(briefs[0])):
            raise ValueError("当前简报不唯一或内容已变化，请核对本轮冻结的交接文件。")
        return {**args,"path":briefs[0]}
    if (directory and name in ("read", "read_image") and isinstance(args, dict) and project
            and getattr(factory, "repo", None) == project and isinstance(args.get("path"), str)):
        checkout = project / directory
        target = project / args["path"]
        if target.is_relative_to(checkout) and factory.verified_handoff(target.relative_to(checkout)):
            return {**args, "path":target.relative_to(checkout).as_posix()}
        # A direct child's handoff may use a path relative to the receiving
        # worker. Only resolve existing files below that registered checkout.
        value = args["path"]
        local = Path(value)
        if (relative_check_path(value) and len(local.parts) >= 3 and local.parts[0] == ".worktrees"
                and ".worktrees" not in local.parts[1:] and not target.exists()):
            child = checkout / local.parts[0] / local.parts[1]
            source = checkout / local
            try:
                if Path(native_path(source)).is_file() and source.resolve() == source:
                    registered_slice(factory, project, child)
                    return {**args, "path":source.relative_to(project).as_posix()}
            except (OSError, ValueError, RuntimeError):
                pass
    if (not directory and project and isinstance(args, dict)
            and name in ("read", "read_image", "page_text", "page_interact", "page_screenshot")):
        args = _read_location(binding, name, args, project, factory)
    if name == "page_interact" and isinstance(args, dict) and "checkpoints" in args:
        images = {case["name"]: case["required_image"] for case in binding.get("acceptance_cases", [])
                  if "required_image" in case}
        raw = args["checkpoints"]
        if images and isinstance(raw, list) and any(isinstance(item, dict) for item in raw):
            raise ValueError("验收截图须明确绑定验收项原名：" + "、".join(images))
        shots = checkpoint_map(raw)
        resolved = {}
        alias = args.get("output")
        reserved = {PureWindowsPath(screenshot_path(binding, path)) for path in images.values()}
        for key, step in shots.items():
            path = images.get(key, key) if images else checkpoint_path(
                key, step, args.get("actions") or [], alias, args.get("motion"))
            if images and path not in images.values():
                # A diagnostic label must work before a case is ready, without
                # writing to that case's evidence file or satisfying its receipt.
                if (key in (".", "..")
                        or any(ch in key for ch in ("/", "\\", ":", "@@")) or any(ord(ch)<32 for ch in key)
                        or Path(key).suffix and not key.endswith(("）", ")"))):
                    raise ValueError("未知截图项，请用本轮名称：" + "、".join(images))
                path = checkpoint_path("frame-" + sha256(key.encode()).hexdigest()[:12], step,
                                       args.get("actions") or [], alias, args.get("motion"))
                if PureWindowsPath(screenshot_path(binding, path)) in reserved:
                    raise ValueError("额外截图不能覆盖验收截图")
            if path == alias:
                alias = None
            absolute = worker_tool_paths(binding, name, {"output": path})["output"]
            if absolute in resolved:
                raise ValueError("同一张图不能绑定两次")
            resolved[absolute] = step
        args = {**args, "checkpoints": resolved}
    if (binding.get("screenshot_owner") and isinstance(args, dict)
            and name in ("page_interact", "page_screenshot", "page_element_screenshot", "read_image", "read")):
        field = "path" if name in ("read_image", "read") else "output"
        if field in args and (actual := screenshot_path(binding, args[field])) != args[field]:
            # Reading the producer's proof is useful before taking a fresh image.
            # Writes and acceptance always use the reviewer's private path.
            root = project / (directory or ".") if project else None
            if (field == "output" or not root or Path(native_path(root / actual)).exists()
                    or not Path(native_path(root / args[field])).exists()):
                args = {**args, field: actual}
    if not directory or not isinstance(args, dict):
        return args
    if name == "bash" and shell_dir and not args.get("cwd"):
        # An explicit cwd remains relative to the assigned tree, including ".".
        return {**args, "cwd": shell_dir}
    if name in {"page_screenshot", "page_interact", "page_layout", "page_outline", "page_components",
                "page_element_screenshot"}:
        fields: tuple[str, ...] = ("path", "output")
    elif name in {"image_crop", "image_validate"}:
        fields = ("path", "output")
    elif name in {"image_diff", "image_palette"}:
        fields = ("reference", "candidate")
    elif name == "image_montage":
        fields = ("output",)
        if isinstance(args.get("paths"), list):
            args = {**args, "paths": [worker_tool_paths(binding, "read_image", {"path": value})["path"]
                                      for value in args["paths"]]}
    elif name in {"read", "write_file", "edit_file", "read_image", "glob", "grep", "page_text"}:
        fields = ("path",)
    elif name in {"git", "bash"}:
        fields = ("cwd",)
    else:
        return args
    bound = args
    for field in fields:
        default = "." if field == "cwd" or name in {"glob", "grep"} else None
        value = args.get(field, default)
        if not isinstance(value, str) or (not value and (field == "output" or name in {"page_screenshot", "page_text", "page_interact"})):
            continue
        relative = Path(value)
        if not relative.anchor and relative.parts[:1] not in ((".worktrees",), ("forchat-input",)):
            bound = {**bound, field: (Path(directory) / relative).as_posix()}
    return bound


def assign_paths(args, factory, parent, project, template, key, retained=None, preview=False, *, base=None):
    # Explicit paths from saved/older dispatches keep their original meaning.
    explicit = args.get("paths") or []
    origin = (parent.dispatch_preflight or {}).get("slice_checkout")
    if (origin and not template.implementation_worktree and getattr(template, "dispatch_acceptance", None) == "review"
            and getattr(template, "shared_check_script", "")):
        return _bind_page_review(args, Path(origin), explicit)
    if not factory or not template.implementation_worktree:
        return args
    if explicit and (not preview or len(explicit) != 1 or (project / explicit[0]).exists()):
        return args
    container = project / origin / ".worktrees" if origin else factory.target_root
    suffix = sha256(f"{parent.id}\0{template.name}\0{key}".encode()).hexdigest()[:20]
    tree = Path(origin or ".")
    if not preview:
        options = {"base": base} if base is not None else {}
        allocated = factory.available_slice(container / suffix, project / tree, retained, **options)
        tree = allocated.relative_to(project)
    def bind(value):
        if explicit and relative_check_path(value):
            path = Path(value)
            return (tree / path.relative_to(explicit[0])).as_posix() if path.is_relative_to(explicit[0]) else value
        if not relative_check_path(value) or ".worktrees" in Path(value).parts:
            raise ValueError(f"派单需要切片内的相对路径：{value}")
        return (tree / value).as_posix()

    return _bind_dispatch_files({**args, "paths": [tree.as_posix()]}, bind)


def registered_slice(factory, project, checkout):
    tree = project / checkout
    factory.validate_bound(str(tree.relative_to(factory.target_root)), tree)
    return tree


def _path_in_slice(tree: Path, path: Path) -> Path | None:
    if path.is_relative_to(tree):
        return path
    if ".worktrees" not in path.parts:
        return tree / path
    return None


def repair_write_paths(paths, recipient, factory, project):
    """Resolve repair paths against the original recipient's assignment."""
    directory = (recipient.dispatch_preflight or {}).get("slice_checkout")
    if not directory or not isinstance(paths, list) or not paths or recipient.scope != [directory]:
        return paths
    if not factory or not relative_check_path(directory):
        raise ValueError("找不到原负责人已登记的工作树，无法核对返修路径。")
    tree = Path(directory)
    try:
        checkout = registered_slice(factory, project, directory)
        if checkout.resolve(strict=True) != checkout:
            raise ValueError("登记的工作树路径发生变化。")
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("找不到原负责人已登记的工作树，无法核对返修路径。") from exc
    return [_bind_existing_slice_path(tree, value) for value in paths]


def _bind_existing_slice_path(tree, value, *, action="返修"):
    if not relative_check_path(value) or ":" in value or "\x00" in value:
        raise ValueError(f"{action}需要原工作树中的相对文件路径：{value}")
    path = _path_in_slice(tree, Path(value))
    if path is None:
        raise ValueError(f"{action}不能越出原工作树 {tree.as_posix()}：{value}")
    return path.as_posix()


def bind_existing_command_cases(cases, directory):
    return _bind_dispatch_files({"acceptance_cases": cases},
                                lambda value: _bind_existing_slice_path(Path(directory), value))


def local_baselines(factory, scope):
    """Only host-pinned task inputs may live outside the checkout, never executable checks."""
    local = []
    for value in scope.get("baseline_files", []):
        path = Path(value)
        if path.parts[:1] != ("forchat-input",):
            local.append(value)
        elif not factory.verified_handoff(path):
            raise ValueError(f"交接文件未由本轮宿主固定或内容已变化：{value}")
    return local


def bind_slice_check_scope(scope, cases, directory, factory):
    shared = set(scope.get("baseline_files", [])) - set(local_baselines(factory, scope))
    return _bind_dispatch_files({"check_scope": scope, "acceptance_cases": cases},
                                lambda path: _bind_existing_slice_path(Path(directory), path, action="验收"),
                                shared_baselines=shared)["check_scope"]


def bind_worker_checks(binding, checks, root):
    directory = binding.get("slice_checkout") or binding.get("tool_directory")
    if not directory:
        return checks
    tree = Path(directory)
    checkout = root / tree
    if checkout.resolve() != checkout or not checkout.is_relative_to(root):
        raise ValueError("契约检查的原工作树绑定已变化")

    def bind(value):
        path = _bind_existing_slice_path(tree, value, action="契约检查")
        target = (root / path).resolve()
        if not target.is_relative_to(checkout) or ".worktrees" in target.relative_to(checkout).parts:
            raise ValueError(f"契约检查不能越出原工作树 {tree.as_posix()}：{value}")
        return path

    return _bind_dispatch_files({"required_checks": checks}, bind)["required_checks"]


def _bind_page_review(args, tree, explicit):
    if explicit and (not isinstance(explicit, list) or any(
            not relative_check_path(path) or not Path(path).is_relative_to(tree) for path in explicit)):
        raise ValueError(f"单页独验只能使用原切片 {tree.as_posix()} 的路径，建议省略 paths。")

    def bind(value):
        if not relative_check_path(value):
            raise ValueError(f"单页独验路径必须相对于原切片：{value}")
        path = _path_in_slice(tree, Path(value))
        if path is None:
            raise ValueError(f"单页独验不能越出原切片 {tree.as_posix()}：{value}")
        return path.as_posix()

    return _bind_dispatch_files(args, bind)


def _bind_dispatch_files(args, bind, *, shared_baselines=()):
    args = deepcopy(args)
    shared = shared_inputs(args)
    case_names = {case["name"] for case in args.get("acceptance_cases") or []
                  if isinstance(case, dict) and isinstance(case.get("name"), str)}
    def files(mapping, field):
        if field not in mapping:
            return
        if not isinstance(mapping[field], list):
            raise ValueError(f"{field} 须为路径数组")
        bound: list[str | dict] = []
        for item in mapping[field]:
            if field == "baseline_files" and isinstance(item, str) and item in shared_baselines:
                bound.append(Path(item).as_posix())
            elif field in ("required_reads", "required_inputs") and isinstance(item, str) and item in shared:
                bound.append(item)
            elif isinstance(item, dict):
                path = item.get("path")
                if field == "required_inputs" and isinstance(path, str) and path in shared:
                    bound.append(item)
                else:
                    bound.append(dict(item, path=bind(path)))
            else:
                bound.append(bind(item))
        mapping[field] = bound
    def checks(items):
        if not isinstance(items, list):
            raise ValueError("检查项须为数组")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("检查项须声明脚本")
            script = item.get("script")
            item.update(script=bind(script), cwd=bind(item.get("cwd") or "."))
            if not item.get("name") and script in case_names:
                item["name"] = script
    for field in ("required_inputs", "required_outputs", "required_reads"):
        files(args, field)
    if "required_checks" in args:
        checks(args["required_checks"])
    scope = args.get("check_scope")
    if isinstance(scope, dict):
        for field in ("candidate_files", "baseline_files"):
            files(scope, field)
        checks(scope.get("checks", []))
    for case in args.get("acceptance_cases") or []:
        if isinstance(case, dict):
            for field in ("inputs","outputs"):
                files(case, field)
    return args
