"""LAN tests run over explicit loopback interfaces only. No access to another device."""

from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from test_desktop_authority import service
from test_project_remote import application

from forchat import lan_network
from forchat.input_snapshot import tree_sha256
from forchat.project_deploy import ProjectDeployments

LOCAL = "127.0.0.1"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("FORCHAT_LAN_INTERFACE", LOCAL)
    monkeypatch.setattr(lan_network, "announce", lambda *_: SimpleNamespace(close=lambda: None))


def enable(host, endpoint):
    return host(endpoint + "/receive", {"transport": "lan", "interface": LOCAL, "entry": "start.py"})


def settings(invite):
    return {
        "kind": "application",
        "transport": "lan",
        "host": LOCAL,
        "port": invite["receiver"]["listenPort"],
        "receiverCode": invite["code"],
        "archivePath": "app.zip",
    }


def _job(api, base, action, payload=None):
    job_id = api(base + "/" + action, payload or {}, expect=202)["id"]
    end = monotonic() + 18
    while monotonic() < end:
        state = api(base)
        last = state["history"][0]
        assert last["id"] == job_id
        if last["status"] != "running":
            assert last["status"] != "failed", last
            return state
        sleep(0.04)
    raise AssertionError("operation timed out")


def test_lan_pair_publish_restart_revoke_and_repair_without_ssh(tmp_path, monkeypatch):
    def no_ssh(*args, **kwargs):
        raise AssertionError("LAN must not start OpenSSH")

    monkeypatch.setattr("forchat.remote_link.pinned_ssh_argv", no_ssh)
    with service(tmp_path / "one") as (api, controller), service(tmp_path / "two") as (host, receiver):
        tasks = controller.project_tasks
        pid = tasks.sessions.create_project("source")["id"]
        rid = receiver.project_tasks.sessions.create_project("dest")["id"]
        base = "/projects/" + pid + "/deployment"
        remote = "/projects/" + rid + "/deployment"
        source = tmp_path / "accepted"
        source.mkdir()
        application(source, "app")
        record = {"number": 2, "accepted_sha256": tree_sha256(source)}
        monkeypatch.setattr(tasks, "accepted_version", lambda p, v: (source, record))
        assert api(base + "/networks")["interfaces"][0]["address"] == LOCAL
        invite = enable(host, remote)
        assert invite["receiver"]["transport"] == "lan"
        code = invite["code"]
        assert len(code) == 8 and code.isdecimal()
        assert code not in str(host(remote)) and "secret" not in str(host(remote))
        good = settings(invite)
        invalid = {**good, "receiverCode": f"{(int(code) + 1) % 10**8:08d}"}
        api(base, invalid, expect=400)
        assert api(base)["target"] is None
        api(base, {**good, "identityFile": "not-applicable"}, expect=400)
        api(base, {**good, "archivePath": "../unsafe.zip"}, expect=400)
        configured = api(base, good)
        assert configured["paired"] and "receiverCode" not in configured["target"]
        assert "username" not in configured["target"]
        assert host(remote)["receiver"]["projectId"] == pid
        api(base, good, expect=400)
        assert api(base + "/probe", {})["ok"]
        assert _job(api, base, "publish", {"versionId": "release2"})["current"]["version"] == "v2"
        first = host(remote)["receiver"]["process"]
        assert first["status"] == "running" and first["pid"] == api(base + "/status", {})["process"]["pid"]
        assert _job(api, base, "restart")["connection"]["process"]["pid"] != first["pid"]
        assert _job(api, base, "stop")["connection"]["process"]["status"] == "stopped"
        assert _job(api, base, "start")["connection"]["process"]["status"] == "running"
        assert not ProjectDeployments(tasks).state(pid)["paired"]
        stored = (tasks.deployment.root / pid / "state.json").read_text(encoding="utf-8")
        assert code not in stored and "secret" not in stored and "receiverCode" not in stored
        host(remote + "/revoke", {})
        assert not api(base + "/status", {})["ok"]
        again = enable(host, remote)
        updated = api(base, settings(again))
        assert updated["target"]["receiverId"] == configured["target"]["receiverId"]
        assert api(base + "/probe", {})["current"]["versionId"] == "release2"
        host(remote + "/revoke", {})


def test_only_local_network_endpoints_are_accepted():
    for host in [
        "8.8.8.8",
        "localhost",
        "127.0.0.1:8000",
        "0.0.0.0",
        "169.254.169.254",
        "224.0.0.251",
        "192.168.1.2",
    ]:
        with pytest.raises(ValueError):
            lan_network.route(host, 45000)
    for port in (True, 0, 22, 65536):
        with pytest.raises(ValueError):
            lan_network.route(LOCAL, port)
    assert lan_network.route(LOCAL, 45000).address == LOCAL


def test_windows_desktop_keeps_the_real_python_process_when_lan_deps_use_a_venv(tmp_path):
    import json
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    node = shutil.which("node")
    if sys.platform != "win32" or not node:
        pytest.skip("Windows desktop interpreter selection")
    runtime = tmp_path / "ForChat" / "runtime"
    real = runtime / "python" / "python.exe"
    wrapper = runtime / "venv" / "Scripts" / "python.exe"
    packages = runtime / "venv" / "Lib" / "site-packages"
    for path in (real, wrapper):
        path.parent.mkdir(parents=True)
        path.touch()
    packages.mkdir(parents=True)
    source = Path(__file__).resolve().parents[1] / "apps/desktop/scripts/python_runtime.cjs"
    script = """
const {desktopPython} = require(process.argv[1]);
const env = {LOCALAPPDATA:process.argv[2], PYTHONPATH:'existing'};
const chosen = desktopPython(env);
console.log(JSON.stringify([chosen, env.PYTHONPATH, desktopPython({FORCHAT_PYTHON:'explicit'})]));
"""
    chosen, search, override = json.loads(subprocess.check_output(
        [node, "-e", script, str(source), str(tmp_path)], encoding="utf-8", errors="replace", timeout=15
    ))
    assert Path(chosen) == real
    assert search.split(";") == [str(packages), "existing"]
    assert override == "explicit"


def test_private_adapter_selection_excludes_tunnels_and_unrelated_networks(monkeypatch):
    import ifaddr

    monkeypatch.delenv("FORCHAT_LAN_INTERFACE")

    def adapter(name, addr, prefix):
        return SimpleNamespace(
            nice_name=name, ips=[SimpleNamespace(is_IPv4=True, ip=addr, network_prefix=prefix)]
        )

    monkeypatch.setattr(
        ifaddr,
        "get_adapters",
        lambda: [
            adapter("Public", "203.0.113.2", 24),
            adapter("Tail", "100.100.11.22", 32),
            adapter("Virtual tunnel", "10.20.0.1", 24),
            adapter("Ethernet", "192.168.8.3", 24),
            adapter("Local", "127.0.0.1", 8),
            adapter("Auto", "169.254.7.5", 16),
        ],
    )
    ethernet, virtual = lan_network.interfaces()
    assert ethernet.name == "Ethernet" and virtual.address == "10.20.0.1"
    assert lan_network.route("192.168.8.55", 49001) == ethernet
    for host in ("192.168.8.255", "192.168.8.0", "192.168.8.3", "192.168.9.3", "10.20.0.2", "8.8.8.8"):
        with pytest.raises(ValueError):
            lan_network.route(host, 49001, ethernet.address)
    info = SimpleNamespace(
        type=lan_network._SERVICE,
        properties={b"v": b"1", b"name": b"PC\n", b"code": b"forbidden"},
        port=52111,
        parsed_addresses=lambda: ["10.20.0.2", "192.168.8.66"],
    )
    assert lan_network._record(info, ethernet) == {"name": "PC", "host": "192.168.8.66", "port": 52111}
    info.parsed_addresses = lambda: ["1.1.1.1"]
    assert lan_network._record(info, ethernet) is None


def test_only_a_live_single_use_pin_can_establish_a_session(tmp_path, monkeypatch):
    from forchat import remote_lan

    clock = [100.0]
    monkeypatch.setattr(remote_lan, "monotonic", lambda: clock[0])
    with service(tmp_path) as (api, manager):
        local = manager.project_tasks.sessions.create_project("sender")["id"]
        receiver = manager.project_tasks.sessions.create_project("receiver")["id"]
        base = "/projects/" + local + "/deployment"
        dest = "/projects/" + receiver + "/deployment"
        first = enable(api, dest)
        clock[0] += 301
        assert api(dest)["receiver"]["pairing"] == "expired"
        api(base, settings(first), expect=400)
        second = api(dest + "/renew", {})
        wrong = {**settings(second), "receiverCode": f"{(int(second['code']) + 1) % 10**8:08d}"}
        for _ in range(5):
            api(base, wrong, expect=400)
        assert api(dest)["receiver"]["pairing"] == "expired"
        api(base, settings(second), expect=400)
        final = api(dest + "/renew", {})
        assert api(base, settings(final))["paired"]
        assert api(dest)["receiver"]["pairing"] == "paired"
        api(dest + "/renew", {}, expect=400)
        api(base, settings(final), expect=400)
        assert api(base + "/probe", {})["ok"]


def test_session_pins_ephemeral_receiver_certificate_and_rejects_plaintext(tmp_path):
    import socket

    from forchat.remote_lan import pair
    from forchat.remote_link import Receiver

    first = Receiver(tmp_path / "a", "start.py", transport="lan", interface=LOCAL)
    other = Receiver(tmp_path / "b", "start.py", transport="lan", interface=LOCAL)
    try:
        settings = {"host": LOCAL, "port": first.lan.port}
        ticket = pair(settings, first.code, "p-test")
        with pytest.raises(ValueError, match="证书"):
            ticket.connect({**settings, "port": other.lan.port})
        assert not other.state()["projectId"]
        with socket.create_connection((LOCAL, first.lan.port), timeout=3) as sock:
            sock.sendall(b'{"mode":"session"}\n')
            try:
                assert b"nonce" not in sock.recv(2000)
            except ConnectionResetError:
                pass
        assert not list((tmp_path / "a").rglob("*.pem"))
    finally:
        first.close()
        other.close()
