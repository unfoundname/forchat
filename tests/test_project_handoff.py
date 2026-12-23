"""Installing live-project handoffs preserves the user's existing working tree."""
import os

import pytest

from forchat.project_handoff import install_project_handoff


def test_handoff_installs_only_staged_files_and_tolerates_retry(tmp_path):
    source = tmp_path / "source"
    handoff = tmp_path / "handoff"
    brief = "forchat-input/turn/brief.json"
    source.mkdir()
    (handoff / brief).parent.mkdir(parents=True)
    (source / "local.txt").write_bytes(b"uncommitted")
    (handoff / brief).write_bytes(b'{"goal":"review original"}')
    (handoff / "original.bin").write_bytes(b"original")
    install_project_handoff(handoff, source)
    before = (source / brief).stat()
    install_project_handoff(handoff, source)
    assert os.path.samestat(before, (source / brief).stat())
    assert (source / brief).read_bytes() == (handoff / brief).read_bytes()
    assert (source / "original.bin").read_bytes() == b"original"
    assert (source / "local.txt").read_bytes() == b"uncommitted"
    assert not list(source.rglob(".forchat-handoff-*"))


def test_handoff_preflights_conflict_before_adding_other_inputs(tmp_path):
    source = tmp_path / "source"
    handoff = tmp_path / "handoff"
    source.mkdir()
    handoff.mkdir()
    (handoff / "original.bin").write_bytes(b"new")
    (handoff / "request.json").write_bytes(b"confirmed")
    (source / "request.json").write_bytes(b"user changes")
    with pytest.raises(ValueError, match="冲突"):
        install_project_handoff(handoff, source)
    assert (source / "request.json").read_bytes() == b"user changes"
    assert not (source / "original.bin").exists()


def test_handoff_refuses_shared_file_identity_and_private_paths(tmp_path):
    source = tmp_path / "source"
    handoff = tmp_path / "handoff"
    source.mkdir()
    handoff.mkdir()
    external = tmp_path / "outside"
    external.write_bytes(b"same")
    os.link(external, source / "image.bin")
    (handoff / "image.bin").write_bytes(b"same")
    with pytest.raises(ValueError, match="普通文件"):
        install_project_handoff(handoff, source)
    (handoff / "image.bin").unlink()
    (handoff / ".git").mkdir()
    (handoff / ".git" / "config").write_bytes(b"unsafe")
    with pytest.raises(ValueError, match="交接路径"):
        install_project_handoff(handoff, source)
    assert external.read_bytes() == b"same"
    assert not (source / ".git").exists()


def test_handoff_rejects_directory_link_before_publishing(tmp_path):
    source = tmp_path / "source"
    handoff = tmp_path / "handoff"
    outside = tmp_path / "outside"
    source.mkdir()
    outside.mkdir()
    (handoff / "forchat-input").mkdir(parents=True)
    (handoff / "forchat-input" / "brief.json").write_bytes(b"private")
    link = source / "forchat-input"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="普通目录"):
        install_project_handoff(handoff, source)
    assert not list(outside.iterdir())
