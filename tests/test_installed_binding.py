import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from forchat.command_result import WORKBENCH_PACKAGE_BINDING
from forchat.installed_binding import (
    bind_runtime, pin_workbench_registration, pinned_workbench_registration, read_workbench_registration,
    register, registered,
)


@pytest.fixture
def adapter_layout(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    adapter = tmp_path / "bundle" / "adapter.py"
    adapter.parent.mkdir()
    helpers = adapter.parent / "support"
    helpers.mkdir()
    outer = helpers / "pack.py"
    inner = helpers / "toolchain.py"
    outer.write_text(
        "from pathlib import Path\n"
        "from runpy import run_path\n"
        "def evidence():\n"
        "    return run_path(str(Path(__file__).with_name('toolchain.py')))['ABI']\n",
        encoding="utf-8",
    )
    inner.write_text("ABI = 'pinned'\n", encoding="utf-8")
    adapter.write_text(
        "from pathlib import Path\n"
        "from runpy import run_path\n"
        "ROOT = Path(__file__).resolve().parent\n"
        "(ROOT / 'imported').touch()\n"
        "def build():\n"
        "    (ROOT / 'called').touch()\n"
        "    return run_path(str(ROOT / 'support' / 'pack.py'))['evidence']()\n"
        "def freeze_for(workspace, run_id):\n"
        "    return build()\n"
        "def typecheck_for(workspace):\n"
        "    return build()\n",
        encoding="utf-8",
    )
    config = tmp_path / "settings" / "target.json"
    config.parent.mkdir()
    profile = tmp_path / "profile"
    fields = {
        "project_id": "helper-proof",
        "workspace": "../project",
        "adapter": "../bundle/adapter.py",
        "exe": "example.exe",
        "database": "example.sqlite",
        "write_roots": ["."],
    }

    def write_config(**changes):
        config.write_text(json.dumps({**fields, **changes}), encoding="utf-8")

    def runtime(workspace=source):
        return SimpleNamespace(
            dir=tmp_path / "run",
            workspace=SimpleNamespace(root=workspace),
            external={},
            guard=None,
        )

    paths = ["support/pack.py", "support/toolchain.py"]
    write_config(adapter_helpers=paths)
    return SimpleNamespace(
        config=config, profile=profile, project=fields["project_id"], source=source,
        adapter=adapter, inner=inner, paths=paths, write_config=write_config, runtime=runtime,
    )


@pytest.mark.parametrize("explicit_empty", [False, True])
def test_legacy_registration_and_explicit_empty_keep_existing_shape(adapter_layout, explicit_empty):
    x = adapter_layout
    x.write_config(**({"adapter_helpers": []} if explicit_empty else {}))
    record = register(x.profile, x.config)
    assert set(record) == {"project_id", "config", "config_sha256", "adapter_sha256"}
    assert registered(x.profile, x.project) == record
    runtime = x.runtime()
    bind_runtime(runtime, x.config)
    assert runtime.installed_delivery.typechecker() == "pinned"


def test_registered_nested_helpers_are_sealed_relative_to_adapter(adapter_layout):
    x = adapter_layout
    record = register(x.profile, x.config)
    expected = {name: hashlib.sha256((x.adapter.parent / name).read_bytes()).hexdigest()
                for name in x.paths}
    assert record["adapter_helper_root"] == str(x.adapter.parent)
    assert record["adapter_helper_sha256"] == expected
    assert registered(x.profile, x.project) == record
    runtime = x.runtime()
    bind_runtime(runtime, x.config, registration=record)
    assert runtime.installed_delivery.typechecker() == "pinned"


def test_changed_declared_transitive_helper_blocks_before_adapter_import(adapter_layout):
    x = adapter_layout
    record = register(x.profile, x.config)
    x.inner.write_text("ABI = 'edited'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="辅助文件已更改"):
        registered(x.profile, x.project)
    with pytest.raises(ValueError, match="辅助文件已更改"):
        bind_runtime(x.runtime(), x.config, registration=record)
    assert not x.adapter.with_name("imported").exists()


def test_changed_or_removed_helper_blocks_build_and_typecheck_after_binding(adapter_layout):
    x = adapter_layout
    record = register(x.profile, x.config)
    runtime = x.runtime()
    bind_runtime(runtime, x.config, registration=record)
    x.inner.write_text("ABI = 'edited'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="辅助文件已更改"):
        runtime.installed_delivery.builder()
    x.inner.unlink()
    with pytest.raises(ValueError, match="辅助文件不可读"):
        runtime.installed_delivery.typechecker()
    assert not x.adapter.with_name("called").exists()


def test_unregistered_helper_config_and_helper_within_current_candidate_are_rejected(adapter_layout):
    x = adapter_layout
    with pytest.raises(ValueError, match="须先由本机注册"):
        bind_runtime(x.runtime(), x.config)
    record = register(x.profile, x.config)
    with pytest.raises(ValueError, match="越出受信范围"):
        bind_runtime(x.runtime(x.inner.parent), x.config, registration=record)
    assert not x.adapter.with_name("imported").exists()


@pytest.mark.parametrize("name", [
    "../outside.py", "support/../adapter.py", "support//pack.py", "adapter.py",
    "C:/outside.py", r"support\pack.py", "support/pack.py:alternative", ".",
])
def test_helper_paths_fail_closed(adapter_layout, name):
    x = adapter_layout
    x.write_config(adapter_helpers=[name])
    with pytest.raises(ValueError, match="辅助文件|adapter_helpers"):
        register(x.profile, x.config)


def test_non_regular_hardlinked_or_missing_helpers_are_rejected(adapter_layout):
    x = adapter_layout
    x.write_config(adapter_helpers=["support"])
    with pytest.raises(ValueError, match="辅助文件不可读"):
        register(x.profile, x.config)
    x.write_config(adapter_helpers=x.paths)
    try:
        os.link(x.inner, x.inner.with_name("alias.py"))
    except OSError:
        pytest.skip("test filesystem does not support hard links")
    with pytest.raises(ValueError, match="辅助文件不可读"):
        register(x.profile, x.config)


@pytest.mark.parametrize("linked_directory", [False, True])
def test_symlinked_helper_file_or_parent_is_rejected(adapter_layout, linked_directory):
    x = adapter_layout
    if linked_directory:
        link = x.adapter.with_name("linked")
        destination = x.inner.parent
        declared = "linked/toolchain.py"
    else:
        link = x.adapter.with_name("linked.py")
        destination = x.inner
        declared = "linked.py"
    try:
        link.symlink_to(destination, target_is_directory=linked_directory)
    except OSError:
        pytest.skip("test account cannot create symlinks")
    x.write_config(adapter_helpers=[declared])
    with pytest.raises(ValueError, match="辅助文件不可读"):
        register(x.profile, x.config)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_windows_junction_parent_is_rejected(adapter_layout):
    x = adapter_layout
    alias = x.adapter.with_name("junction")
    created = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(x.inner.parent)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=10,
    )
    if created.returncode:
        pytest.skip("test filesystem cannot create a Windows directory junction")
    x.write_config(adapter_helpers=["junction/toolchain.py"])
    with pytest.raises(ValueError, match="辅助文件不可读"):
        register(x.profile, x.config)


def test_frozen_workbench_binding_remains_readable_without_reauthorizing_package_writes(adapter_layout):
    x = adapter_layout
    run = x.runtime().dir
    spec = {"command": ["node", "scripts/package.mjs"], "output": "release/setup.exe",
            "portable_input": "release/app.zip", "extractor": x.paths[0]}
    assert read_workbench_registration(run) is None
    x.write_config(adapter_helpers=x.paths, workbench_package=spec)
    old = register(x.profile, x.config)
    pin_workbench_registration(run, (x.profile, x.project), x.source)
    frozen = {"profile": str(x.profile.resolve()), "installed": old}
    assert read_workbench_registration(run) == frozen
    assert pinned_workbench_registration(run, spec["command"], ()) == old

    x.write_config(adapter_helpers=x.paths, workbench_package=spec, isolated_windows_executor="new-windows-guest")
    register(x.profile, x.config)
    assert read_workbench_registration(run) == frozen
    with pytest.raises(ValueError, match="与运行开始时不同"):
        pinned_workbench_registration(run, spec["command"], ())
    assert not x.adapter.with_name("imported").exists()

    marker = run / WORKBENCH_PACKAGE_BINDING
    for altered in ({**frozen, "profile": "relative"}, {**frozen, "installed": {**old, "project_id": "../other"}},
                    {**frozen, "installed": {**old, "adapter_sha256": "missing"}},
                    {**frozen, "installed": {**old, "workbench_package": {**spec, "output": "../setup.exe"}}}):
        marker.write_text(json.dumps(altered), encoding="utf-8")
        with pytest.raises(ValueError, match="Workbench 打包"):
            read_workbench_registration(run)
