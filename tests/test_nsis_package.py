import json
import os
import struct
import zlib
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from forchat import package_binary, workbench_packaging
from forchat.command_result import (
    WORKBENCH_VERIFY_COMMAND,
    AcceptedPackageCommand,
    observe_command,
    read_workbench_installation_manifest,
)
from forchat.installed_binding import pin_workbench_registration, register
from forchat.installed_delivery import installer_digest
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
from forchat.package_binary import verify_nsis_package
from forchat.primitives import EventLog


def nsis(*records: bytes, flags=0) -> bytes:
    pe = bytearray(512)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 60, 64)
    struct.pack_into("<4sHH", pe, 64, b"PE\0\0", 0x14c, 1)
    struct.pack_into("<II", pe, 64 + 24 + 16, 256, 256)
    contents = b"".join(struct.pack("<I", len(record)) + record for record in records) + bytes(512)
    header = struct.pack("<I16sII", flags, b"\xef\xbe\xad\xdeNullsoftInst", 0, len(contents) + 32)
    return bytes(pe) + header + contents + struct.pack("<I", zlib.crc32(header + contents))


@pytest.fixture
def built_package(tmp_path):
    paths = (tmp_path / "setup.exe", tmp_path / "remove.exe", tmp_path / "app-64.7z")
    uninstaller = nsis(flags=1)
    archive = b"7z\xbc\xaf\x27\x1c" + bytes(range(100))
    contents = (nsis(uninstaller, archive), uninstaller, archive)
    for path, data in zip(paths, contents, strict=True):
        path.write_bytes(data)
    hashes = {k: sha256(v).hexdigest() for k, v in zip(
        ("installer_sha256", "uninstaller_sha256", "archive_sha256"), contents, strict=True,
    )}
    return paths, hashes


def test_readback_recomputes_exact_hashes_and_spans(built_package):
    (installer, uninstaller, archive), hashes = built_package
    proof = verify_nsis_package(installer, uninstaller, archive, **hashes)

    assert proof["installer"]["sha256"] == installer_digest(installer) == hashes["installer_sha256"]
    assert proof["installer"]["offset"] == 512
    assert proof["installer"]["offset"] + proof["installer"]["span"] == installer.stat().st_size
    for role, path, fingerprint in zip(
        ("embedded_uninstaller", "embedded_x64_archive"), (uninstaller, archive),
        (hashes["uninstaller_sha256"], hashes["archive_sha256"]), strict=True,
    ):
        record = proof[role]
        embedded = installer.read_bytes()[record["data_offset"]:record["data_offset"] + record["bytes"]]
        assert sha256(embedded).hexdigest() == record["sha256"] == fingerprint
        assert embedded == path.read_bytes()


@pytest.mark.parametrize("field", ["installer_sha256", "uninstaller_sha256", "archive_sha256"])
def test_rejects_unchanged_package_if_any_witness_is_for_another_candidate(built_package, field):
    paths, hashes = built_package
    hashes[field] = "0" * 64
    with pytest.raises(ValueError, match="differs"):
        verify_nsis_package(*paths, **hashes)


def test_rejects_changed_bytes_and_duplicate_stored_records_even_without_prior_installer_hash(built_package):
    (installer, uninstaller, archive), hashes = built_package
    del hashes["installer_sha256"]
    original = installer.read_bytes()
    installer.write_bytes(original[:-5] + bytes([original[-5] ^ 1]) + original[-4:])
    with pytest.raises(ValueError, match="CRC32"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)

    installer.write_bytes(nsis(uninstaller.read_bytes(), archive.read_bytes(), archive.read_bytes()))
    with pytest.raises(ValueError, match="more than one stored NSIS record"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


def test_deflated_nsis_uninstaller_requires_exact_uncompressed_bytes_and_bounds(built_package):
    (installer, uninstaller, archive), hashes = built_package
    del hashes["installer_sha256"]
    remove = nsis(bytes(range(256)) * 640, flags=1)
    uninstaller.write_bytes(remove)
    hashes["uninstaller_sha256"] = sha256(remove).hexdigest()

    def pack(body, tail=b"", twice=False):
        encoder = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        payload = encoder.compress(body) + encoder.flush() + tail
        records = [payload, payload] if twice else [payload]
        contents = bytearray(nsis(*records, archive.read_bytes()))
        offset = 512 + 28
        for record in records:
            struct.pack_into("<I", contents, offset, len(record) | 0x80000000)
            offset += len(record) + 4
        struct.pack_into("<I", contents, len(contents)-4, zlib.crc32(contents[512:-4]))
        installer.write_bytes(contents)

    pack(remove)
    proof = verify_nsis_package(installer, uninstaller, archive, **hashes)
    record = proof["embedded_uninstaller"]
    assert record["compression"] == "deflate" and record["packed_bytes"] < record["bytes"] == len(remove)
    assert record["sha256"] == hashes["uninstaller_sha256"]
    for invalid in (remove[:-1], remove + b"extra", remove[:-1] + bytes([remove[-1] ^ 1])):
        pack(invalid)
        with pytest.raises(ValueError):
            verify_nsis_package(installer, uninstaller, archive, **hashes)
    pack(remove, tail=b"ignored")
    with pytest.raises(ValueError):
        verify_nsis_package(installer, uninstaller, archive, **hashes)
    pack(remove, twice=True)
    with pytest.raises(ValueError, match="more than one"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


def test_rejects_wrong_embedded_bytes_with_an_equivalent_prefix_and_size(built_package):
    (installer, uninstaller, archive), hashes = built_package
    del hashes["installer_sha256"]
    payload = archive.read_bytes()
    tampered = payload[:-1] + bytes([payload[-1] ^ 1])
    installer.write_bytes(nsis(uninstaller.read_bytes(), tampered))

    with pytest.raises(ValueError, match="embedded x64 archive differs"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


def test_rejects_uninstaller_found_only_nested_in_the_archive(built_package):
    (installer, uninstaller, archive), hashes = built_package
    del hashes["installer_sha256"]
    remove = uninstaller.read_bytes()
    nested_payload = archive.read_bytes() + struct.pack("<I", len(remove)) + remove
    hashes["archive_sha256"] = sha256(nested_payload).hexdigest()
    archive.write_bytes(nested_payload)
    installer.write_bytes(nsis(nested_payload))

    with pytest.raises(ValueError, match="records overlap"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


def test_rejects_unsafe_artifacts_and_size_outside_bound(built_package, monkeypatch):
    (installer, uninstaller, archive), hashes = built_package
    link = archive.with_name("other.7z")
    os.link(archive, link)
    with pytest.raises(FileNotFoundError):
        verify_nsis_package(installer, uninstaller, link, **hashes)
    link.unlink()

    monkeypatch.setattr(package_binary, "_MAX_PACKAGE_BYTES", installer.stat().st_size - 1)
    with pytest.raises(ValueError, match="size outside the readback limit"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


def test_generic_windows_installer_format_check_remains_independent_of_nsis(built_package):
    (installer, uninstaller, archive), hashes = built_package
    original = installer.read_bytes()
    generic_pe = original[:512]
    installer.write_bytes(generic_pe)
    assert installer_digest(installer) == sha256(generic_pe).hexdigest()
    with pytest.raises(ValueError, match="bounded NSIS"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)

    truncated = bytearray(original)
    struct.pack_into("<H", truncated, 64 + 20, len(truncated))
    installer.write_bytes(truncated)
    with pytest.raises(ValueError, match="truncated PE section table"):
        verify_nsis_package(installer, uninstaller, archive, **hashes)


@pytest.mark.parametrize("damaged_payload", [False, True])
def test_admitted_workbench_exports_exact_verified_installer_manifest(tmp_path, built_package, monkeypatch, damaged_payload):
    from forchat.heavy_node_commands import fingerprint

    (package, uninstaller, archive), evidence = built_package
    checkout, registration, profile, run = (tmp_path / name for name in ("tree", "adapter", "profile", "run"))
    for folder in (checkout / "release", checkout / "out", registration, run):
        folder.mkdir(parents=True)
    output, portable, entry = "release/setup.exe", "release/app.zip", "resources/app/out/index.html"
    commit = "a" * 40
    argv = ["node", "scripts/package.mjs"]
    manifest, lock = b'{"name":"fixture"}', b"lockfileVersion: '9.0'\n"
    key = fingerprint(manifest, lock)
    cache = run / "node-environments"
    original = fingerprint(manifest, b"")
    source = cache / original / "ready"
    node = Path("node_modules/.forchat-runtime/node.exe")
    (source / node.parent).mkdir(parents=True)
    (source / node).write_bytes(b"managed fixture")
    (cache / key).mkdir()
    (cache / key / "source-key").write_text(original, encoding="ascii")
    for directory in (checkout, source):
        (directory / "package.json").write_bytes(manifest)
        (directory / "pnpm-lock.yaml").write_bytes(lock)
    files = {"app.exe": package.read_bytes()[:512], entry: b"<main>Trusted renderer</main>",
             "resources/app/assets/table.json": b"[1,2]"}
    (checkout / "out/index.html").write_bytes(files[entry])
    with ZipFile(checkout / portable, "w") as bundle:
        for path, data in files.items():
            bundle.writestr(path, data)
    zip_sha = sha256((checkout / portable).read_bytes()).hexdigest()
    build_sha = sha256(files[entry]).hexdigest()
    registration_file = registration / "config.json"
    registration_file.write_text(json.dumps({"project_id": "test-project", "workspace": str(checkout),
        "adapter": "adapter.py", "exe": "app.exe", "database": "db.sqlite", "write_roots": ["out"],
        "adapter_helpers": ["7za.exe"], "workbench_package": {"command": argv, "output": output,
        "portable_input": portable, "extractor": "7za.exe"}}), encoding="utf-8")
    (registration / "7za.exe").write_bytes(b"operator-pinned extractor fixture")
    index = {"source_commit": commit, "portable_build_input": {"source_commit": commit,
             "portable_zip_sha256": zip_sha, "build_sha256_by_path": {"out/index.html": build_sha}},
             "second_pass_compiler_exit": 0, "installer_executed": False,
             "generated_bootstrap_executed": False, "application_executed": False,
             "installer": {"sha256": evidence["installer_sha256"]},
             "embedded_uninstaller": {"sha256": evidence["uninstaller_sha256"]},
             "embedded_x64_archive": {"sha256": evidence["archive_sha256"]},
             "embedded_app_verification": {"renderer_entry": entry}}
    assets = {"setup.exe": package.read_bytes(), "exported-uninstaller.exe": uninstaller.read_bytes(),
              "app-64.7z": archive.read_bytes(), "nsis-engineering-receipt.json": json.dumps(index).encode()}
    (registration / "adapter.py").write_text(
        "from subprocess import CompletedProcess\n"
        "def package_for(accepted, stage, timeout):\n"
        f"    ready = stage.parent / 'node-environments' / {key!r} / 'ready'\n"
        f"    assert (ready / {node.as_posix()!r}).read_bytes() == b'managed fixture'\n"
        f"    for name, data in {assets!r}.items():\n"
        "        (stage / name).write_bytes(data)\n"
        "    return CompletedProcess(accepted.argv, 0, '', '')\n", encoding="utf-8")
    register(profile, registration_file)
    pin_workbench_registration(run, (profile, "test-project"), checkout)

    def extract(cmd, *, cwd, timeout):
        assert Path(cmd[2]).read_bytes() == archive.read_bytes()
        destination = Path(cmd[3][2:])
        for path, content in files.items():
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"different bytes" if path.endswith("table.json") and damaged_payload else content)
        return CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(workbench_packaging, "git_at", lambda *args, **kwargs: CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(workbench_packaging, "GitWorktreeFactory", SimpleNamespace(revision=lambda _: commit))
    monkeypatch.setattr(workbench_packaging.subproc, "run", extract)

    def unexpected_install(*args, **kwargs):
        pytest.fail("packaging must reuse the prepared cache")

    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", unexpected_install)
    accepted = AcceptedPackageCommand("owner:build", checkout, commit, tuple(argv),
        ((portable, zip_sha), ("out/index.html", build_sha)), (output,), (("out/index.html", build_sha),),
        "b" * 64, build_source_commit=commit, portable_source_commit=commit, portable_outputs=((portable, zip_sha),))
    log = EventLog(run)
    try:
        worker = SimpleNamespace(id="workbench", delivery=1)
        with isolation_scope(ProjectIsolation()), workspace_scope(checkout), observe_command(
                log, worker, {"ts": 1.0, "tool_call_id": "package"}, accepted):
            result = workbench_packaging.run_workbench_package(run, {"command": argv, "observe_outputs": [output]})
        row, = log.query(type="command_observations")
        if damaged_payload:
            assert "exit=1" in result and "便携包和待打包目录的内容不一致" in result
            assert "installer_manifest" not in row and not (checkout / output).exists()
            assert not list((run / "artifacts").glob("workbench-installation-*.json"))
            return
        digest = evidence["installer_sha256"]
        assert "exit=0" in result and installer_digest(checkout / output) == digest
        reference = row["installer_manifest"]
        assert reference["path"] in result and row["inspected_installer"] == {output: digest}
        assert read_workbench_installation_manifest(run, row) == {"source_commit": commit, "installer_sha256": digest,
            "installer_output": output, "renderer_entry": entry,
            "payload": {name: sha256(content).hexdigest() for name, content in files.items()}}
        verify = replace(accepted, case="verify", argv=WORKBENCH_VERIFY_COMMAND,
                         inputs=((output, digest),), outputs=(), package_call=(worker.id, 1, 1.0))

        def verify_with(admitted):
            with isolation_scope(ProjectIsolation()), workspace_scope(checkout), observe_command(
                    log, worker, {"ts": 2.0, "tool_call_id": "verify"}, admitted):
                return workbench_packaging.run_workbench_package(run, {"command": list(admitted.argv)})

        checked = verify_with(verify)
        assert "exit=0" in checked and digest in checked and reference["path"] in checked
        assert "exit=0" in verify_with(replace(verify, argv=("node", "scripts/verify-package.mjs")))
        assert "exit=1" in verify_with(replace(verify, package_call=("another-worker", 1, 1.0)))
        assert "exit=1" in verify_with(replace(verify, source_commit="f" * 40))
        (checkout / output).write_bytes(b"changed installer")
        assert "exit=1" in verify_with(verify)
        with pytest.raises(ValueError, match="来源不一致"):
            read_workbench_installation_manifest(run, {**row, "inspected_installer": {output: "f" * 64}})
        with pytest.raises(ValueError, match="路径无效"):
            read_workbench_installation_manifest(run, {**row, "installer_manifest": {**reference, "path": "../copy.json"}})
        (run / reference["path"]).write_bytes(b"tampered manifest")
        with pytest.raises(ValueError, match="字节与宿主摘要不匹配"):
            read_workbench_installation_manifest(run, row)
    finally:
        log.close()


def test_package_retry_reads_only_the_exact_previous_portable_journal_witness(tmp_path):
    from forchat.workflows.delivery.workbench_evidence import _replayed_portable_outputs

    checkout = tmp_path / "checkout"
    worker = SimpleNamespace(id="n024-workbench")
    commit, previous, current = "a" * 40, "b" * 64, "c" * 64
    receipt = {"ok": True, "source_commit": commit, "delivery": 4, "call_ts": 1.0, "created": {}}
    command = {"owner": "owner:build", "case": "portable", "checkout": str(checkout), "source_commit": commit,
               "outputs": ["release/new.zip", "release/unchanged.zip"]}
    relocated = {"before": {"state": "file", "sha256": previous, "mtime_ns": 10},
                 "after": {"state": "file", "sha256": current, "mtime_ns": 20}}
    log = EventLog(tmp_path / "run")
    try:
        log.append("command_observations", worker_id=worker.id, delivery=4, call_ts=1.0,
                   accepted_command=command, observations=[
                       {"path": "release/new.zip", **relocated},
                       {"path": "release/other.zip", **relocated},
                       {"path": "release/unchanged.zip", **relocated,
                        "before": {"state": "file", "sha256": current, "mtime_ns": 10}},
                       {"source": "command", "outer_exit": 0},
                   ])
        runtime = SimpleNamespace(log=log)
        assert _replayed_portable_outputs(runtime, worker, checkout, receipt) == {"release/new.zip": current}
        assert not _replayed_portable_outputs(runtime, worker, checkout, {**receipt, "delivery": 5})
        assert not _replayed_portable_outputs(runtime, worker, checkout, {**receipt, "source_commit": "d" * 40})
        assert not _replayed_portable_outputs(runtime, worker, tmp_path / "other-checkout", receipt)
    finally:
        log.close()
