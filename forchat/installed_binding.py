"""Project-scoped, operator-registered packaging adapters, outside candidate workspaces."""
import hashlib
import importlib.util
import json
import re
from pathlib import Path, PureWindowsPath

from .atomic_file import open_resolved_file, read_regular_file, write_atomic_text
from .check_specs import relative_check_path
from .command_result import WORKBENCH_PACKAGE_BINDING
from .installed_delivery import InstalledDelivery, digest
from .project_input import ordinary_project_file
from .workflow_package import SAFE_ID

_HELPER_HASHES = "adapter_helper_sha256"
_REGISTRATION_LIMIT = 32768
_RUN_REGISTRATION = "installed-project.json"


def _workbench_spec(config):
    if "workbench_package" not in config:
        return None
    spec = config["workbench_package"]
    fields = {"command", "output", "portable_input", "extractor"}
    if (not isinstance(spec, dict) or not fields <= set(spec) <= fields | {"elevate_helper"}
            or not isinstance(spec["command"], list) or not 1 <= len(spec["command"]) <= 16
            or not all(isinstance(part, str) and 1 <= len(part) <= 512 and not re.search(r"[\x00-\x1f]", part)
                       for part in spec["command"])):
        raise ValueError("Workbench 打包登记须声明精确命令、安装器和便携包输入")
    for key, suffix in (("output", ".exe"), ("portable_input", ".zip")):
        name = spec[key]
        if (not relative_check_path(name) or Path(name).as_posix() != name
                or Path(name).suffix.lower() != suffix or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
                or any(part.endswith((".", " ")) or PureWindowsPath(part).is_reserved() for part in Path(name).parts)):
            raise ValueError("Workbench 打包路径须为项目内的规范文件路径")
    for role in ("extractor", "elevate_helper"):
        if role in spec and (not isinstance(spec[role], str) or spec[role] not in config.get("adapter_helpers", [])):
            raise ValueError("Workbench 打包工具和额外载荷须登记为有摘要的适配器辅助文件")
    return spec


def read_config(path):
    config = json.loads(path.read_text(encoding="utf8"))
    if not SAFE_ID.fullmatch(config["project_id"]):
        raise ValueError("安装适配器的项目编号无效")
    base = path.resolve().parent
    source = (base / config["workspace"]).resolve()
    adapter = (base / config["adapter"]).resolve(strict=True)
    if adapter.is_relative_to(source) or base.is_relative_to(source):
        raise ValueError("安装适配器及验收存储须位于开发工作区之外")
    for key in ("exe", "database"):
        value = Path(config[key])
        if value.anchor or ".." in value.parts or not value.name:
            raise ValueError(f"{key} 须为安装目录或验收 profile 内的相对路径")
    if any(not (source / item).resolve().is_relative_to(source) for item in config["write_roots"]):
        raise ValueError("代码写入范围越界")
    if not isinstance(config.get("adapter_helpers", []), list):
        raise ValueError("adapter_helpers 须为适配器目录内的相对路径数组")
    if "isolated_windows_executor" in config:
        executor = config["isolated_windows_executor"]
        if not isinstance(executor, str) or not SAFE_ID.fullmatch(executor):
            raise ValueError("隔离 Windows 执行器须有有效的登记编号")
    if "isolated_windows_ssh" in config:
        from .installed_controller import windows_ssh_settings

        if "isolated_windows_executor" not in config:
            raise ValueError("Windows SSH 控制端需要登记独立执行器")
        ssh = windows_ssh_settings(config["isolated_windows_ssh"])
        for name in ("identityFile", "knownHostsFile"):
            path = Path(ssh[name]).expanduser()
            if not path.is_absolute() or path.resolve().is_relative_to(source):
                raise ValueError("Windows 安装控制端的主机密钥和登录身份须位于项目之外")
    _workbench_spec(config)
    return config,source,adapter


def _helper_hashes(cfg, source, adapter, workspace=None):
    hashes = {}
    seen = set()
    for name in cfg.get("adapter_helpers", []):
        if not relative_check_path(name) or re.search(r'[<>:"\\|?*\x00-\x1f]', name):
            raise ValueError("adapter_helpers 须为适配器目录内的相对路径")
        relative = Path(name)
        if (not relative.parts or relative.as_posix() != name or
                any(part.endswith((".", " ")) or PureWindowsPath(part).is_reserved() for part in relative.parts)):
            raise ValueError("adapter_helpers 须为适配器目录内的规范相对路径")
        target = adapter.parent / relative
        if (target in seen or target == adapter or target.is_relative_to(source) or
                workspace is not None and target.is_relative_to(workspace)):
            raise ValueError(f"安装适配器辅助文件重复或越出受信范围：{name}")
        seen.add(target)
        try:
            with open_resolved_file(lambda: ordinary_project_file(adapter.parent, relative)) as (_, stream, _):
                hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"安装适配器辅助文件不可读或不是普通文件：{name}") from exc
    return hashes


def _base_registration(path, cfg, adapter):
    record = {"project_id":cfg["project_id"], "config":str(path), "config_sha256":digest(path),
              "adapter_sha256":digest(adapter)}
    if spec := _workbench_spec(cfg):
        record["workbench_package"] = spec
    if executor := cfg.get("isolated_windows_executor"):
        record["isolated_windows_executor"] = executor
    return record


def _verify_helpers(cfg, source, adapter, record, workspace=None):
    hashes = _helper_hashes(cfg, source, adapter, workspace)
    if (hashes != record.get(_HELPER_HASHES, {}) or
            hashes and record.get("adapter_helper_root") != str(adapter.parent)):
        raise ValueError("项目安装适配器的辅助文件已更改，请用本机配置重新注册")


def _verify_registration(path, cfg, source, adapter, record, workspace=None):
    expected = _base_registration(path, cfg, adapter)
    if (any(record.get(name) != value for name, value in expected.items())
            or record.get("workbench_package") != expected.get("workbench_package")
            or record.get("isolated_windows_executor") != expected.get("isolated_windows_executor")):
        raise ValueError("项目安装适配器已更改，请用本机配置重新注册")
    _verify_helpers(cfg, source, adapter, record, workspace)


def registration_snapshot(path):
    path = path.resolve(strict=True)
    cfg, source, adapter = read_config(path)
    record = _base_registration(path, cfg, adapter)
    if helpers := _helper_hashes(cfg, source, adapter):
        record[_HELPER_HASHES] = helpers
        record["adapter_helper_root"] = str(adapter.parent)
    return record


def _write_registration(path, record):
    content = json.dumps(record, ensure_ascii=False, indent=2)
    if len(content.encode("utf-8")) > _REGISTRATION_LIMIT:
        raise ValueError("安装适配器登记超出可读取的大小上限")
    write_atomic_text(path, content)


def pin_registration(run, registration):
    _write_registration(run / _RUN_REGISTRATION, registration)


def pinned_registration(run):
    path = run / _RUN_REGISTRATION
    if not path.is_file():
        raise ValueError("本轮缺少宿主冻结的安装目标绑定")
    data = read_regular_file(path, _REGISTRATION_LIMIT)
    if not data:
        raise ValueError("本轮安装目标绑定不可读")
    record = json.loads(data)
    if (not isinstance(record, dict) or not isinstance(record.get("project_id"), str)
            or not SAFE_ID.fullmatch(record["project_id"])):
        raise ValueError("本轮安装目标绑定无效")
    return record


def register(profile, path):
    record = registration_snapshot(path)
    target = profile / "project-tasks" / record["project_id"] / "installed-target.json"
    _write_registration(target, record)
    return record


def registered(profile, project_id):
    if not SAFE_ID.fullmatch(project_id):
        raise ValueError("项目编号无效")
    path=profile/"project-tasks"/project_id/"installed-target.json"
    if not path.is_file():
        raise ValueError("此项目尚未注册安装目标。使用 --installed-delivery CONFIG --register 绑定已有的受信任适配器。")
    data=read_regular_file(path,_REGISTRATION_LIMIT)
    if not data:
        raise ValueError("安装目标绑定不可读")
    record=json.loads(data)
    config=Path(record["config"])
    cfg,source,adapter=read_config(config)
    if cfg["project_id"]!=project_id:
        raise ValueError("项目安装适配器已更改，请用本机配置重新注册")
    _verify_registration(config, cfg, source, adapter, record)
    return record


def pin_workbench_registration(run, project_memory, working_directory=None):
    if project_memory is None:
        return
    profile, project_id = project_memory
    if not SAFE_ID.fullmatch(project_id):
        raise ValueError("项目编号无效")
    profile = profile.resolve()
    path = profile / "project-tasks" / project_id / "installed-target.json"
    if not path.is_file():
        return
    raw = read_regular_file(path, _REGISTRATION_LIMIT)
    if not raw or not json.loads(raw).get("workbench_package"):
        return
    record = registered(profile, project_id)
    _, source, _ = read_config(Path(record["config"]))
    if working_directory is not None and working_directory.resolve() != source:
        raise ValueError("Workbench 适配器登记与项目工作目录不一致")
    _write_registration(run / WORKBENCH_PACKAGE_BINDING, {"profile": str(profile), "installed": record})


def read_workbench_registration(run):
    """Read the run's frozen packaging authority without loading the current adapter."""
    marker = run / WORKBENCH_PACKAGE_BINDING
    if not marker.exists() and not marker.is_symlink():
        return None
    if marker.resolve() != marker.absolute() or not (raw := read_regular_file(marker, _REGISTRATION_LIMIT)):
        raise ValueError("Workbench 打包登记不可读")
    binding = json.loads(raw)
    if not isinstance(binding, dict) or set(binding) != {"profile", "installed"}:
        raise ValueError("Workbench 打包登记格式无效")
    record = binding["installed"]
    profile = binding["profile"]
    if (not isinstance(profile, str) or not Path(profile).is_absolute() or str(Path(profile).resolve()) != profile
            or not isinstance(record, dict) or not isinstance(record.get("project_id"), str)
            or not SAFE_ID.fullmatch(record["project_id"]) or not isinstance(record.get(_HELPER_HASHES), dict)
            or "workbench_package" not in record):
        raise ValueError("Workbench 打包登记的项目或宿主存储无效")
    paths = (record.get("config"), record.get("adapter_helper_root"))
    hashes = (record.get("config_sha256"), record.get("adapter_sha256"), *record[_HELPER_HASHES].values())
    if (any(not isinstance(path, str) or not Path(path).is_absolute() or str(Path(path)) != path
            or ".." in Path(path).parts for path in paths)
            or any(not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest) for digest in hashes)):
        raise ValueError("Workbench 打包登记的适配器路径或摘要无效")
    _workbench_spec({"workbench_package": record["workbench_package"], "adapter_helpers": list(record[_HELPER_HASHES])})
    return binding


def pinned_workbench_registration(run, command, outputs):
    if (binding := read_workbench_registration(run)) is None:
        return None
    record = binding["installed"]
    spec = record["workbench_package"]
    if spec["command"] != command and spec["output"] not in outputs:
        return None
    profile = Path(binding["profile"])
    if registered(profile, record["project_id"]) != record:
        raise ValueError("Workbench 打包登记与运行开始时不同")
    return record


def load_installed_adapter(config, workspace, *, registration=None):
    config = config.resolve(strict=True)
    cfg,source,adapter=read_config(config)
    if adapter.is_relative_to(workspace) or config.parent.is_relative_to(workspace):
        raise ValueError("验收工具不能位于本次候选内")
    if registration is not None:
        _verify_registration(config, cfg, source, adapter, registration, workspace)
    elif cfg.get("adapter_helpers"):
        raise ValueError("声明了辅助文件的安装适配器须先由本机注册")
    program = read_regular_file(adapter, 2**20)
    if program is None or (registration is not None
            and hashlib.sha256(program).hexdigest() != registration["adapter_sha256"]):
        raise ValueError("项目安装适配器已更改或不可读取")
    spec=importlib.util.spec_from_file_location("project_installed_adapter",adapter)
    host=importlib.util.module_from_spec(spec)
    exec(compile(program, str(adapter), "exec"), host.__dict__)

    def checked_call(action, *args):
        if cfg.get("adapter_helpers"):
            _verify_helpers(cfg, source, adapter, registration, workspace)
        return action(*args)

    return cfg, source, host, checked_call


def bind_isolated_executor(cfg, host, checked_call, registration, workspace):
    executor = cfg.get("isolated_windows_executor")
    if executor is None:
        return None
    run_case = getattr(host, "exercise_isolated_windows", None)
    ssh = cfg.get("isolated_windows_ssh")
    if registration is None or (not callable(run_case) and ssh is None):
        raise ValueError("隔离 Windows 目标需要已登记的执行器适配器")
    if ssh is not None and callable(run_case):
        raise ValueError("同一独立 Windows 目标只能登记一个执行器")
    if ssh is not None:
        from .installed_controller import exercise_over_ssh

        def exercise_isolated(request, capture):
            if any(Path(ssh[key]).expanduser().resolve().is_relative_to(workspace)
                   for key in ("identityFile", "knownHostsFile")):
                raise ValueError("Windows 安装控制端密钥不能来自验收候选")
            return exercise_over_ssh(ssh, request, capture)
    else:
        def exercise_isolated(request, capture):
            return checked_call(run_case, request, capture)

    return executor, exercise_isolated


def bind_runtime(rt, config, *, registration=None):
    workspace = rt.workspace.root.resolve()
    cfg, source, host, checked_call = load_installed_adapter(config, workspace, registration=registration)
    if hasattr(host, "freeze_for") and hasattr(host, "typecheck_for"):
        def builder():
            return checked_call(host.freeze_for, workspace, rt.dir.name)

        def checker():
            return checked_call(host.typecheck_for, workspace)
    elif workspace == source:
        def builder():
            return checked_call(host.freeze)

        def checker():
            return checked_call(host.typecheck)
    else:
        raise ValueError("适配器未提供 freeze_for/typecheck_for，不能将另一份工作区构建成当前候选")
    isolated = bind_isolated_executor(cfg, host, checked_call, registration, workspace)
    svc=InstalledDelivery(rt,builder,cfg["exe"],cfg["database"],
                          cfg.get("app_env",{}),checker,isolated_executor=isolated)
    rt.installed_delivery=svc
    rt.external.update(svc.tools())
    previous=rt.guard
    def authorized(name, raw, scope):
        if name in ("write_file","edit_file"):
            value=json.loads(raw)
            path=(workspace/value["path"]).resolve()
            if not any(path.is_relative_to((workspace/part).resolve()) for part in cfg["write_roots"]):
                return "路径超出本次实现范围"
        return previous(name,raw,scope) if previous else None
    rt.guard=authorized
