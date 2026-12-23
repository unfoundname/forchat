"""Run an operator-registered NSIS adapter behind the Workbench package gate."""
from __future__ import annotations

import json
import shutil
import stat
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess, SubprocessError
from tempfile import TemporaryDirectory

from forchat import subproc

from .atomic_file import native_path, open_resolved_file, ordinary_project_file, read_regular_file
from .check_evidence import candidate_fingerprints
from .command_result import (
    WORKBENCH_VERIFY_COMMAND,
    current_accepted_package,
    read_workbench_installation_manifest,
    record_inspected_installer,
)
from .installed_binding import (
    load_installed_adapter,
    pinned_workbench_registration,
    read_workbench_registration,
)
from .installed_delivery import digest, freeze_portable_build_payload, publish_verified_installer
from .isolation import ProjectIsolation, current, isolation_scope, resolve_cwd, workspace_scope
from .package_binary import verify_nsis_package
from .primitives.store import EventLog
from .secrets_runtime import redact_secrets
from .text import clip_text
from .tools._command_witness import CommandWitness
from .worktree import GitWorktreeFactory, git_at

_active = ContextVar("forchat_workbench_package_active", default=False)


@contextmanager
def _private_stage(parent, prefix):
    if parent.resolve(strict=True) != parent or not parent.is_dir():
        raise ValueError("Workbench 暂存根不是绑定的普通目录")
    # Keep the extended path for TemporaryDirectory's recursive cleanup.
    # Tools receive the equivalent normal path under the verified parent.
    with TemporaryDirectory(prefix=prefix, dir=native_path(parent)) as folder:
        stage = parent / Path(folder).name
        if stage.resolve(strict=True) != stage:
            raise ValueError("Workbench 暂存目录经过链接")
        yield stage


def _current_inputs(accepted):
    checkout = accepted.checkout
    state = git_at(checkout, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=no", timeout=10)
    expected = dict((*accepted.inputs, *accepted.build_outputs))
    if (state.returncode or state.stdout or GitWorktreeFactory.revision(checkout) != accepted.source_commit
            or any(ordinary_project_file(checkout, Path(path)) is None for path in expected)
            or candidate_fingerprints(checkout, list(expected)) != expected):
        raise ValueError("Workbench 打包的提交、前置输入或构建产物已变化")


def _verified_installer(stage, accepted, spec, registration, cfg, timeout):
    receipt_path = ordinary_project_file(stage, Path("nsis-engineering-receipt.json"))
    data = read_regular_file(receipt_path, 4 * 1024**2) if receipt_path else None
    if not data:
        raise ValueError("可信适配器未生成本轮 NSIS 回执")
    report = json.loads(data)
    build = report["portable_build_input"]
    if (report["source_commit"] != accepted.source_commit or build["source_commit"] != accepted.source_commit
            or build["portable_zip_sha256"] != dict(accepted.inputs)[spec["portable_input"]]
            or build["build_sha256_by_path"] != dict(accepted.build_outputs)
            or report["second_pass_compiler_exit"] != 0
            or any(report.get(flag) is not False for flag in (
                "installer_executed", "generated_bootstrap_executed", "application_executed",
            ))):
        raise ValueError("NSIS 回执与本轮冻结构建输入不一致")
    installer = stage / Path(spec["output"]).name
    evidence = verify_nsis_package(
        installer, stage / "exported-uninstaller.exe", stage / "app-64.7z",
        installer_sha256=report["installer"]["sha256"],
        uninstaller_sha256=report["embedded_uninstaller"]["sha256"],
        archive_sha256=report["embedded_x64_archive"]["sha256"],
    )
    payload = _verify_embedded_payload(stage, installer, evidence, report, accepted, spec, registration, cfg, timeout)
    return installer, evidence["installer"]["sha256"], payload


def _verify_embedded_payload(stage, installer, evidence, report, accepted, spec, registration, cfg, timeout):
    helper_hashes = registration["adapter_helper_sha256"]
    helper_root = Path(registration["adapter_helper_root"])
    embedded = evidence["embedded_x64_archive"]
    with _private_stage(stage, "readback-") as private:
        archive, extractor, unpacked = private / "embedded.7z", private / "7za.exe", private / "app"
        with open_resolved_file(lambda: ordinary_project_file(stage, installer.relative_to(stage))) as (_, binary, _):
            binary.seek(embedded["data_offset"])
            remaining = embedded["bytes"]
            with archive.open("xb") as target:
                while remaining:
                    chunk = binary.read(min(1024**2, remaining))
                    if not chunk:
                        raise ValueError("安装器内嵌归档在读回期间截断")
                    target.write(chunk)
                    remaining -= len(chunk)
        if digest(archive) != embedded["sha256"]:
            raise ValueError("读回输入与已核验的内嵌归档不一致")
        archive.chmod(stat.S_IREAD)
        with open_resolved_file(lambda: ordinary_project_file(helper_root, Path(spec["extractor"]))) as (_, stream, _):
            with extractor.open("xb") as target:
                shutil.copyfileobj(stream, target)
        if digest(extractor) != helper_hashes[spec["extractor"]]:
            raise ValueError("提取器与宿主登记的摘要不一致")
        with workspace_scope(private):
            extracted = subproc.run([str(extractor), "x", str(archive), "-o" + str(unpacked), "-y"],
                                    cwd=private, timeout=timeout)
        if extracted.returncode or digest(archive) != embedded["sha256"]:
            raise ValueError("无法从同一内嵌归档读回实际安装载荷")
        extras = {"resources/elevate.exe": helper_hashes[spec["elevate_helper"]]} if "elevate_helper" in spec else {}
        return freeze_portable_build_payload(
            {"payload_root": str(unpacked), "renderer_entry": report["embedded_app_verification"]["renderer_entry"]},
            cfg["exe"], workspace=accepted.checkout, archive=accepted.checkout / spec["portable_input"],
            archive_sha256=dict(accepted.inputs)[spec["portable_input"]],
            build_to_payload={path: f"resources/app/{path}" for path, _ in accepted.build_outputs},
            approved_extras=extras,
        )


def run_workbench_package(run_dir, args, *, frozen_cache=None, toolchain=None) -> str | None:
    argv = args.get("command")
    if verify := current_accepted_package("verify"):
        return _verify_workbench_package(run_dir, args, verify)
    if argv == list(WORKBENCH_VERIFY_COMMAND):
        return "错误：宿主验包只能在已登记的原 owner:build 冻结验包阶段执行。"
    accepted = current_accepted_package()
    try:
        registration = pinned_workbench_registration(run_dir, argv, accepted.outputs if accepted else ())
        if registration is None:
            return None
        spec = registration["workbench_package"]
        checkout, problem = resolve_cwd(args.get("cwd", ""))
        policy = current()
        if (_active.get() or not accepted or accepted.owner != "owner:build" or problem
                or not isinstance(policy, ProjectIsolation) or policy.process == "none"
                or policy.filesystem not in {"workspace", "temp"}
                or checkout != accepted.checkout or tuple(spec["command"]) != accepted.argv
                or argv != spec["command"] or accepted.outputs != (spec["output"],)
                or args.get("observe_outputs") != list(accepted.outputs)
                or not dict(accepted.portable_outputs).get(spec["portable_input"])
                or accepted.build_source_commit != accepted.source_commit
                or accepted.portable_source_commit != accepted.source_commit):
            raise ValueError("Workbench 安装器只能由宿主签收的同一打包用例执行")
        cfg, _, adapter, checked_call = load_installed_adapter(
            Path(registration["config"]), checkout, registration=registration,
        )
        callback = getattr(adapter, "package_for", None)
        if not callable(callback):
            raise ValueError("已登记的适配器没有提供 package_for")
        _current_inputs(accepted)
        private = run_dir.absolute()
        if private.resolve() != private or not private.is_dir():
            raise ValueError("Workbench 打包暂存目录不能经过链接")
        witness = CommandWitness(checkout, list(accepted.outputs), False)
    except (KeyError, OSError, ValueError, TypeError, RuntimeError, SubprocessError) as exc:
        return f"错误：Workbench 可信打包未执行：{redact_secrets(str(exc))}"

    token = _active.set(True)
    code, stdout, stderr = 1, "", ""
    try:
        timeout = max(1.0, min(600.0, float(args.get("timeout_seconds", 120))))
        deadline = time.monotonic() + timeout
        if (checkout / "pnpm-lock.yaml").is_file():
            from .heavy_node_commands import reuse_workbench_dependency_cache
            reuse_workbench_dependency_cache(checkout, private / "node-environments", frozen_cache=frozen_cache,
                                             toolchain=toolchain, deadline=deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Workbench 打包时限在依赖复用期间耗尽")
        with _private_stage(private, "nsis-") as stage:
            with isolation_scope(replace(policy, network="none")), workspace_scope(stage):
                process = checked_call(callback, accepted, stage, remaining)
                if not isinstance(process, CompletedProcess) or type(process.returncode) is not int:
                    raise ValueError("可信适配器未返回实际编译进程状态")
                stdout, stderr = process.stdout or "", process.stderr or ""
                if process.returncode == 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError("Workbench 打包时限在读回前耗尽")
                    installer, sha256, payload = _verified_installer(stage, accepted, spec, registration, cfg, remaining)
            if process.returncode == 0:
                _current_inputs(accepted)
                publish_verified_installer(stage, installer, sha256, checkout, spec["output"])
                record_inspected_installer(spec["output"], sha256, payload)
            code = process.returncode
    except (KeyError, OSError, ValueError, TypeError, RuntimeError, SubprocessError) as exc:
        code = 1
        stderr = f"{stderr}\nWorkbench 可信打包未签收：{exc}".strip()
    finally:
        _active.reset(token)
    observed = witness.finish(exit_code=code, stdout=stdout, stderr=stderr)
    lines = ["$ " + " ".join(accepted.argv), f"cwd={checkout}", f"exit={code}"]
    for name, content in (("stdout", stdout), ("stderr", stderr)):
        if content:
            lines.append(name + ":\n" + clip_text(redact_secrets(content), 8000, name))
    return "\n".join(lines) + observed


def _verify_workbench_package(run_dir, args, accepted):
    """Read back the exact installer and payload manifest issued by the package stage."""
    checkout, problem = resolve_cwd(args.get("cwd", ""))
    lines = ["$ " + " ".join(accepted.argv), f"cwd={accepted.checkout}"]
    try:
        if (problem or checkout != accepted.checkout or not isinstance(current(), ProjectIsolation)
                or current().process == "none" or args.get("command") != list(accepted.argv)
                or accepted.outputs or not accepted.package_call):
            raise ValueError("验包缺少同一负责人在本轮候选上的可信打包回执")
        binding = read_workbench_registration(run_dir)
        spec = binding["installed"]["workbench_package"]
        pinned_workbench_registration(run_dir, spec["command"], [spec["output"]])
        output = spec["output"]
        worker_id, delivery, call_ts = accepted.package_call
        observation = next((event for event in EventLog.iter_existing(run_dir, require_complete=True)
                            if event["type"] == "command_observations" and event.get("worker_id") == worker_id
                            and event.get("delivery") == delivery and event.get("call_ts") == call_ts), None)
        if not observation or Path(observation.get("accepted_command", {}).get("checkout", "")) != checkout:
            raise ValueError("验包不能引用其他工作树的载荷回执")
        manifest = read_workbench_installation_manifest(run_dir, observation)
        signed_hash = manifest["installer_sha256"]
        if (manifest["source_commit"] != accepted.source_commit or manifest["installer_output"] != output
                or signed_hash != dict(accepted.inputs).get(output)):
            raise ValueError("安装包摘要或提交与本轮可信打包回执不匹配")
        _current_inputs(accepted)
        return "\n".join([*lines, "exit=0", "stdout:", "[verify] PASS 宿主已读回可信 NSIS 载荷清单",
                           f"source_commit={accepted.source_commit}", f"installer_sha256={signed_hash}",
                           f"payload_files={len(manifest['payload'])}",
                           f"manifest={observation['installer_manifest']['path']}"])
    except (AttributeError, KeyError, OSError, ValueError, TypeError, RuntimeError, SubprocessError) as exc:
        return "\n".join([*lines, "exit=1", "stderr:", redact_secrets(str(exc))])
