"""The desktop HTTP edge must use the same plugin graph as Workers and settings."""
from contextlib import closing

from _service_fixture import extensions, settings
from test_desktop_authority import new_session, project_session, service
from test_project_session_agent import _send
from test_workbench_intake import wait_intake

from forchat import plugin_runtime
from forchat.worktree import initialize_snapshot_repository


def test_project_agent_lifecycle_and_distinct_clients(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_DATA_DIR",str(tmp_path/"profile"))
    plugin=extensions(tmp_path/"profile/plugins")

    def no_fallback():
        raise AssertionError("the original provider factory must not be constructed")

    with closing(plugin_runtime.PluginRuntime()) as host:
        monkeypatch.setattr(plugin_runtime,"_RUNTIME",host)
        with service(tmp_path, no_fallback) as (api, manager):
            assert manager.settings_store.services is host.services
            def state():
                return {r["id"]:r.get("lifecycle") for r in api("/plugins/catalog/manifests")["plugins"]}

            assert state()["shared"]["dependents"] == ["example"]
            assert state()["deepseek"]["embedded"]
            assert api("/plugins/deepseek/stop",{})["status"] == "stopped"
            assert api("/settings")["worker_models"]["default"].startswith("deepseek:")
            saved = api("/settings",settings())
            assert saved["service_providers"] == settings()["service_providers"]
            assert "example" in [item["id"] for item in saved["chat_providers"]]
            pid, sid = project_session(tmp_path,api)
            initialize_snapshot_repository(tmp_path/"source", empty=True)
            for session in [sid,new_session(api,{"id":pid,"name":"读数"})]:
                message,_=_send(api,pid,session,"你好")
                reply=wait_intake(api,session)["messages"][-1]
                assert reply.get("reply_to") == message["id"], reply
                assert reply["text"] == "插件回复 · tiny · 1"
            assert api("/plugins/shared/stop",{})["stop"]
            assert state()["example"]["status"] == "waiting"
            assert api("/plugins/example/start",{},expect=202)["status"] == "waiting"
            disabled=api("/settings")
            assert disabled["service_providers"]["terminal"] == "example"
            assert "example" not in [p["id"] for p in disabled["service_options"]["terminal"]]
            assert api("/plugins/shared/start",{})["start"]
            assert state()["example"]["status"] == "running"
            assert api("/plugins/example/restart",{})["restart"]
            assert api("/plugins/deepseek/start",{})["start"]
            assert state()["example"]["dependencies"] == {"prefix":"shared"}
            assert state()["deepseek"]["status"] == "running"
            assert (plugin/"events").read_text("utf8").count("tiny") == 2

def test_explicit_revoke_survives_server_restart_before_plugin_is_loaded(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_DATA_DIR",str(tmp_path))
    folder=extensions(tmp_path/"plugins")
    def start():
        runtime=plugin_runtime.PluginRuntime()
        monkeypatch.setattr(plugin_runtime,"_RUNTIME",runtime)
        return closing(runtime)

    with start(), service(tmp_path) as (api, manager):
        assert api("/plugins/example/revoke",{"permissions":["process"]})["revoked"]
    events=(folder/"events").read_bytes()
    with start() as runtime, service(tmp_path) as (api, manager):
        assert (folder/"events").read_bytes()==events
        assert "example" not in runtime.hosts
        api("/plugins/example/start",{},expect=403)
        assert api("/plugins/example/grant",{"permissions":["process"]})["granted"]
        assert runtime.hosts["example"].status()=="running"
    with start() as runtime:
        plugin_runtime.ensure_started()
        assert runtime.hosts["example"].status()=="running"
        assert (folder/"events").read_text("utf8").splitlines().count("start")==3
