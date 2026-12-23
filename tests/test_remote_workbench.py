"""The real workbench manages a test ZIP via the owner's project API. No system remote desktop is opened."""

import sys
import time

import pytest
from test_desktop_authority import service
from test_project_remote import _through_loopback, application, target

from forchat.input_snapshot import tree_sha256
from forchat.project_deploy import ProjectDeployments
from forchat.project_deploy_transport import file_digest
from forchat.project_state import write_project_state
from forchat.tools.page_layout import _launch
from forchat.ui_assets import ui_root


def _delivery(tasks, project):
    root = tasks._directory(project)
    version = "project-maintenance-" + "d" * 16
    source = root / "versions" / version
    source.mkdir(parents=True)
    package = application(source, "desktop")
    digest = tree_sha256(source)
    row = {
        "run_id": version,
        "number": 1,
        "accepted_sha256": digest,
        "base_run_id": None,
        "summary": "已验收测试应用",
        "checks": [],
        "accepted_at": time.time(),
        "artifacts": [
            {
                "name": package.name,
                "type": "archive",
                "path": "workspace/" + package.name,
                "sha256": file_digest(package),
            }
        ],
    }
    write_project_state(
        root / "binding.json",
        {
            "accepted_run_id": version,
            "accepted_sha256": digest,
            "versions": [row],
        },
    )


@pytest.mark.skipif(
    sys.platform != "win32" or not (ui_root() / "index.html").is_file(),
    reason="requires the integrated workbench and Windows browser",
)
@pytest.mark.parametrize("lan", [True, False], ids=["lan", "ssh"])
def test_remote_project_in_both_directions(tmp_path, monkeypatch, lan):
    from types import SimpleNamespace

    from forchat import lan_network

    pw = pytest.importorskip("playwright.sync_api")
    devices = []

    def announce(interface, port):
        devices.append({"host": interface.address, "port": port, "name": "测试接收电脑"})
        return SimpleNamespace(close=lambda: devices.clear())

    monkeypatch.setenv("FORCHAT_LAN_INTERFACE", "127.0.0.1")
    monkeypatch.setattr(lan_network, "announce", announce)
    monkeypatch.setattr(lan_network, "discover", lambda _: list(devices))

    def ship(config, request, package=None):
        return _through_loopback(config["receiverCode"], request, package)

    def click(page, name):
        page.get_by_role("button", name=name, exact=True).click(timeout=20000)

    with service(tmp_path) as (api, manager), pw.sync_playwright() as driver:
        tasks = manager.project_tasks
        controller = tasks.sessions.create_project("控制端")["id"]
        receiver = tasks.sessions.create_project("接收端")["id"]
        _delivery(tasks, controller)
        tasks.deployment = ProjectDeployments(tasks, ship=None if lan else ship)
        browser = _launch(driver)
        try:
            local = browser.new_page(locale="zh-CN")
            remote = browser.new_page(locale="zh-CN", viewport={"width": 1024, "height": 720})
            remote.goto(f"{api.base}/ui/?project={receiver}&page=remote")
            click(remote, "本机接收")
            if not lan:
                click(remote, "SSH")
            remote.get_by_role("checkbox", name="桌面协助").uncheck()
            remote.get_by_role("checkbox", name="部署并运行应用").check()
            remote.get_by_label("包内启动文件").fill("start.py")
            if lan:
                click(remote, "开启接收并生成配对码")
                code = remote.get_by_label("本次配对码", exact=True).inner_text().replace(" ", "")
            else:
                click(remote, "开启接收并生成授权码")
                code = remote.get_by_label("本次授权码", exact=True).input_value()
            local.goto(f"{api.base}/ui/?project={controller}&page=overview")
            local.locator(".fc-project").get_by_role("button", name="远程", exact=True).click()
            click(local, "添加远程目标")
            dialog = local.get_by_role("dialog")
            if lan:
                dialog.get_by_role("button", name="测试接收电脑").click()
                assert not dialog.locator("input[name=username]").count()
                dialog.get_by_label("配对码", exact=True).fill(code)
                click(local, "配对并连接")
                remote.get_by_text("局域网已配对", exact=True).wait_for()
                assert not remote.get_by_label("本次配对码", exact=True).count()
            else:
                click(local, "SSH")
                config = {**target(tmp_path), "receiverCode": code}
                for field in ("host", "username", "identityFile", "knownHostsFile", "receiverCode"):
                    dialog.locator(f'[name="{field}"]').fill(config[field])
                click(local, "保存并连接")
            local.get_by_text("已连接", exact=True).wait_for()
            click(local, "部署并启动")
            click(local, "确认部署")
            for page in (remote, local):
                pane = page.locator(".fr-page:visible")
                pane.get_by_text("running desktop", exact=True).wait_for(timeout=22000)
                assert pane.evaluate("(el) => el.scrollWidth <= el.clientWidth")
                assert code not in str(page.context.storage_state())
            assert api(f"/projects/{controller}/deployment")["history"][0]["artifactIndex"] == 0
            click(remote, "关闭接收")
            click(remote, "确认关闭")
            remote.get_by_text("允许另一台电脑连接", exact=True).wait_for()
            assert not api(f"/projects/{controller}/deployment/status", {})["ok"]
            local.locator(".fr-page").get_by_text("连接失败", exact=True).wait_for(timeout=15000)
            if lan:
                # The same receiver gets a new port/PIN when it is reopened.
                remote.get_by_label("包内启动文件").fill("start.py")
                click(remote, "开启接收并生成配对码")
                next_code = remote.get_by_label("本次配对码", exact=True).inner_text().replace(" ", "")
                local.get_by_role("button", name="重新配对", exact=True).click(timeout=5000)
                dialog.get_by_role("button", name="测试接收电脑").click()
                dialog.get_by_label("配对码", exact=True).fill(next_code)
                click(local, "配对并连接")
                local.get_by_text("已连接", exact=True).wait_for()
                click(local, "启动")
                remote.get_by_text("running desktop", exact=True).wait_for(timeout=18000)
        finally:
            browser.close()
