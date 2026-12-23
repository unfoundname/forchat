"""The Windows renderer verifier selects the declared backend before Vite imports Rollup."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from forchat import frontend_candidate


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows renderer backend selection")


@pytest.fixture(params=[False, True], ids=["legacy", "exports"])
def renderer(tmp_path, request):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    candidate = tmp_path / "candidate"
    modules = candidate / "node_modules"
    vite = modules / "vite"
    rollup = modules / "rollup"
    wasm = modules / "@rollup" / "wasm-node"
    for directory in (vite / "dist/node", rollup / "dist", wasm / "dist"):
        directory.mkdir(parents=True)

    (vite / "package.json").write_text('{"type":"module"}', encoding="utf8")
    for package_dir, name in ((rollup, "rollup"), (wasm, "@rollup/wasm-node")):
        package = {"name": name, "version": "4.1.0"}
        if request.param:
            package["exports"] = {".": "./dist/native.js", "./dist/native.js": "./dist/native.js"}
        (package_dir / "package.json").write_text(json.dumps(package), encoding="utf8")
    (wasm / "dist/native.js").write_text("exports.parse = () => 'portable';\n", encoding="utf8")
    native = rollup / "dist/native.js"
    native.write_text("exports.parse = () => 'native'; throw new Error('native loader was reached');", encoding="utf8")
    (vite / "dist/node/index.js").write_text(
        "import {parse} from 'rollup/dist/native.js';\n"
        "export const build = ({configFile, build}) => {\n"
        "  if (!configFile.endsWith('vite.config.ts') || !build.outDir.endsWith('web')) throw Error('incorrect build target');\n"
        "  console.log(parse());\n"
        "};\n", encoding="utf8",
    )
    (candidate / "vite.config.ts").write_text("export default {};", encoding="utf8")
    helper = Path(frontend_candidate.__file__).parent / "check_assets" / "vite_renderer.cjs"

    def execute(dependencies):
        (candidate / "package.json").write_text(json.dumps({"devDependencies": dependencies}), encoding="utf8")
        return subprocess.run(
            [node, str(helper), "vite.config.ts", "node_modules"], cwd=candidate,
            capture_output=True, encoding="utf-8", errors="replace", timeout=15,
        )

    return execute, native, wasm


def test_declared_matching_backend_is_selected_before_vite(renderer):
    execute, _, _ = renderer
    result = execute({"@rollup/wasm-node": "4.1.0"})
    assert result.returncode == 0, result.stderr
    assert "Rollup renderer backend: @rollup/wasm-node@4.1.0" in result.stdout
    assert "portable" in result.stdout.splitlines()


def test_incompatible_backend_does_not_modify_the_bridge(renderer):
    execute, native, wasm = renderer
    wasm_manifest = wasm / "package.json"
    package = json.loads(wasm_manifest.read_text(encoding="utf8"))
    package["version"] = "4.0.0"
    wasm_manifest.write_text(json.dumps(package), encoding="utf8")
    original = native.read_bytes()
    result = execute({"@rollup/wasm-node": "4.0.0"})
    assert result.returncode != 0
    assert "requires a matching @rollup/wasm-node version" in result.stderr
    assert "native loader was reached" not in result.stderr
    assert native.read_bytes() == original


def test_undeclared_portable_dependency_preserves_original_build(renderer):
    execute, native, _ = renderer
    original = native.read_bytes()
    result = execute({})
    assert result.returncode != 0
    assert "native loader was reached" in result.stderr
    assert native.read_bytes() == original
