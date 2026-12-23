from pathlib import Path

import pytest

import forchat.nested_pnpm as gateway
from forchat.isolation import ProjectIsolation, isolation_scope


def _script(environment):
    return Path(environment["FORCHAT_PNPM_GATEWAY"]).with_name("pnpm.cmd").read_text("utf8")


def _unexpected_install(*args):
    pytest.fail("Preparing a subprocess environment must not install dependencies")


def test_cold_gateway_selects_the_same_node_as_direct_project_commands(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "package.json").write_text("{}", encoding="utf8")
    resolved = str(tmp_path / "bundled runtime" / "node.exe")
    calls = []

    def run_command_node(name):
        calls.append(name)
        return resolved, None

    monkeypatch.setattr(gateway, "_resolve_executable", run_command_node)
    with isolation_scope(ProjectIsolation(network="none")):
        with gateway.nested_pnpm(project, 5, project, _unexpected_install) as environment:
            assert environment["FORCHAT_PNPM_TREE"] == str(project)
            assert f'"{resolved}" "%~dp0gateway.cjs" %*' in _script(environment)
    assert calls == ["node"]


def test_warm_gateway_uses_the_registered_slice_node(tmp_path, monkeypatch):
    owner = tmp_path / "project" / "packages" / "owner"
    owner.mkdir(parents=True)
    nested = owner / "src"
    nested.mkdir()
    (owner / "package.json").write_text("{}", encoding="utf8")
    pinned = owner / "node_modules" / ".forchat-runtime" / "node.exe"
    pinned.parent.mkdir(parents=True)
    pinned.write_bytes(b"fixture runtime command")
    monkeypatch.setattr(gateway, "_resolve_executable", _unexpected_install)
    with gateway.nested_pnpm(nested, 5, tmp_path / "project", _unexpected_install) as environment:
        assert environment["FORCHAT_PNPM_TREE"] == str(owner)
        assert f'"{pinned}" "%~dp0gateway.cjs" %*' in _script(environment)


@pytest.mark.parametrize("problem", ["node is missing", "node is outside the executable allowlist"])
def test_gateway_without_a_usable_node_keeps_the_managed_route_failed(tmp_path, monkeypatch, problem):
    (tmp_path / "package.json").write_text("{}", encoding="utf8")
    monkeypatch.setattr(gateway, "_resolve_executable", lambda name: (None, problem))
    with isolation_scope(ProjectIsolation(network="none")):
        with gateway.nested_pnpm(tmp_path, 5, tmp_path, _unexpected_install) as environment:
            shim = _script(environment)
            assert "managed pnpm" in shim and "exit /b 1" in shim
            assert "%~dp0gateway.cjs" not in shim


def test_nested_pnpm_does_not_prepare_a_gateway_for_an_unowned_package(tmp_path, monkeypatch):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "package.json").write_text("{}", encoding="utf8")
    monkeypatch.setattr(gateway, "_resolve_executable", _unexpected_install)
    with gateway.nested_pnpm(outside, 5, project, _unexpected_install) as environment:
        assert environment == {}
        assert not (project / ".forchat-sandbox-tmp").exists()
