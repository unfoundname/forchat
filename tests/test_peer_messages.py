"""Informational messages never grant authority to restart a sibling."""

from test_worker_followup import _report, _workflow

from forchat.primitives import Runtime
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_late_peer_information_reaches_live_coordinator_exactly_once(tmp_path):
    first = {"worker_id":"n002-child", "message":"Changed the accepted file formats."}
    responder = TemplateResponder({
        "root": [
            tool_chunks([("spawn", {"template":"child","task":"docs","wait":True})]),
            tool_chunks([("spawn", {"template":"child","task":"backend","wait":True})]),
            _report("finished"),
        ],
        "child": [
            _report("documented"),
            tool_chunks([("send_worker", first)]),
            tool_chunks([("send_worker", {**first, "message":"force followup", "after_delivery":1})]),
            _report("done"),
        ],
    })
    runtime = Runtime(_workflow(), FakeProvider(responder), tmp_path)
    try:
        worker = runtime.start("Implement")
        assert worker.report.verdict == "PASS"
        delivered = runtime.log.query(type="worker_message",worker_id=worker.id)
        assert len(delivered) == 1
        assert delivered[0]["sender"]=="n003-child"
        assert first["message"] in delivered[0]["text"] and "n002-child" in delivered[0]["text"]
        assert runtime.workers["n002-child"].delivery == 1
        assert not runtime.log.query(type="worker_followup_requested")
        first_call,control = [e for e in runtime.log.query(type="tool_result") if e.get("tool")=="send_worker"]
        assert first_call["tool_execution"] == "ok" and "转交" in first_call["result"]
        assert control["tool_execution"] != "ok"
    finally:
        runtime.log.close()
