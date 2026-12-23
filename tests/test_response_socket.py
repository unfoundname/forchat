"""Transport contract at the provider/Worker boundary. No external model."""

import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from forchat.primitives.runtime_errors import ModelConnectionLost, ModelStreamError
from forchat.provider_selection import model_binding, model_transport
from forchat.stream_exec import ProcessStreamFactory


class Connection:
    def __init__(self):
        self.sent = queue.Queue()
        self.incoming = queue.Queue()
        self.closed = False

    def send(self, data):
        self.sent.put(data)

    def recv_bytes(self):
        value = self.incoming.get(timeout=8)
        if isinstance(value, Exception):
            raise value
        return json.dumps(value).encode()

    def emit(self, request, kind, **body):
        self.incoming.put({"type": kind, "stream_id": request["stream_id"], **body})

    def answer(self, request, text):
        self.emit(request, "response.output_text.delta", delta=text)
        self.emit(
            request,
            "response.completed",
            response={
                "status": "completed",
                "id": "resp_" + text,
                "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 101, "output_tokens": 2},
            },
        )


class Endpoint:
    def __init__(self):
        self.connections = queue.Queue()

    @contextmanager
    def connect(self, **options):
        connection = Connection()
        self.connections.put(connection)
        try:
            yield connection
        finally:
            connection.closed = True
            connection.incoming.put(EOFError())


def model():
    provider = model_binding({"id": "openai", "api_key": "local", "base_url": "https://api.openai.com/v1"})
    endpoint = Endpoint()
    provider.inner._client = SimpleNamespace(responses=endpoint, close=lambda: None)
    transport = model_transport(provider, "gpt-6.2-sol", ProcessStreamFactory, configured=True)
    return provider, endpoint, transport


def test_interleaved_workers_share_only_the_socket_and_send_verified_deltas(tmp_path, monkeypatch):
    offline = tmp_path / "chunks.json"
    offline.write_text("[]", encoding="utf8")
    monkeypatch.setenv("FORCHAT_STREAM_CHILD_SCRIPT", str(offline))
    provider, endpoint, request = model()

    def worker(name):
        with provider.worker_session():
            messages = [{"role": "user", "content": name}]
            output = []
            for step in ("one", "two"):
                chunks = list(request(messages, [], threading.Event()))
                text = "".join(c["delta"].get("content", "") for x in chunks for c in x["choices"])
                assert chunks[-1]["usage"]["prompt_tokens"] == 101
                assert chunks[-1]["usage"]["transport"] == "websocket"
                assert chunks[-1]["usage"]["incremental"] is (step == "two")
                output.append(text)
                messages += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": "next " + name},
                ]
            return output

    try:
        with ThreadPoolExecutor(2) as pool:
            pending = {name: pool.submit(worker, name) for name in ("alice", "bob")}
            socket = endpoint.connections.get(timeout=3)
            first = [socket.sent.get(timeout=3) for _ in pending]
            assert len({r["stream_id"] for r in first}) == 2
            for req in reversed(first):
                assert req["type"] == "response.create" and req["store"] is False and "stream" not in req
                socket.answer(req, req["input"][0]["content"] + "1")
            for _ in pending:
                req = socket.sent.get(timeout=3)
                name = req["input"][0]["content"].split()[-1]
                assert req["input"] == [{"role": "user", "content": "next " + name}]
                assert req["previous_response_id"] == "resp_" + name + "1"
                socket.answer(req, name + "2")
            for name, job in pending.items():
                assert job.result(timeout=4) == [name + "1", name + "2"]
            assert endpoint.connections.empty()
    finally:
        provider.inner.close()
    assert socket.closed


def test_connection_loss_discards_an_unfinished_call_and_replays_only_local_context():
    provider, endpoint, request = model()
    messages = [{"role": "user", "content": "do it"}]

    def session():
        with provider.worker_session():
            first = list(request(messages, [], None))
            assert first[-1]["choices"][0]["finish_reason"] == "stop"
            more = [*messages, {"role": "assistant", "content": "ready"}, {"role": "user", "content": "more"}]
            with pytest.raises(ModelConnectionLost):
                list(request(more, [], None))
            return list(request(more, [], None))

    try:
        with ThreadPoolExecutor(1) as pool:
            episode = pool.submit(session)
            old = endpoint.connections.get(timeout=3)
            old.answer(old.sent.get(timeout=3), "ready")
            pending = old.sent.get(timeout=3)
            assert pending["previous_response_id"] == "resp_ready"
            old.emit(pending, "response.function_call_arguments.delta", delta='{"path":')
            old.incoming.put(ConnectionResetError())
            new = endpoint.connections.get(timeout=3)
            fresh = new.sent.get(timeout=3)
            assert "previous_response_id" not in fresh and fresh["stream_id"] != pending["stream_id"]
            assert [v["content"] for v in fresh["input"]] == ["do it", "ready", "more"]
            new.answer(fresh, "ok")
            assert not any(c["delta"].get("tool_calls") for f in episode.result(3) for c in f["choices"])
    finally:
        provider.inner.close()


def test_cancelled_request_and_late_reply_do_not_stop_or_contaminate_a_peer():
    provider, endpoint, request = model()
    stop = threading.Event()
    messages = [{"role": "user", "content": "task"}]
    try:
        with ThreadPoolExecutor(2) as pool:
            one = pool.submit(lambda: list(request(messages, [], stop)))
            sock = endpoint.connections.get(timeout=3)
            old = sock.sent.get(timeout=3)
            two = pool.submit(lambda: list(request(messages, [], None)))
            active = sock.sent.get(timeout=3)
            stop.set()
            with pytest.raises(ModelStreamError, match="cancelled"):
                one.result(timeout=2)
            sock.answer(old, "stale")
            sock.answer(active, "correct")
            assert two.result(2)[0]["choices"][0]["delta"]["content"] == "correct"
            assert not sock.closed
    finally:
        provider.inner.close()


def test_silent_lane_moves_to_a_fresh_socket_while_a_busy_peer_drains(monkeypatch):
    monkeypatch.setenv("FORCHAT_CHUNK_TIMEOUT", "0.45")
    provider, endpoint, request = model()
    messages = [{"role": "user", "content": "continue"}]
    try:
        with ThreadPoolExecutor(2) as pool:
            stuck = pool.submit(lambda: list(request(messages, [], None)))
            old = endpoint.connections.get(timeout=2)
            missed = old.sent.get(timeout=2)
            peer = pool.submit(lambda: list(request(messages, [], None)))
            active = old.sent.get(timeout=2)
            while not stuck.done():
                old.emit(active, "response.output_text.delta", delta=".")
                threading.Event().wait(0.06)
            with pytest.raises(ModelConnectionLost, match="超时"):
                stuck.result()
            retry = pool.submit(lambda: list(request(messages, [], None)))
            new = endpoint.connections.get(timeout=1)
            fresh = new.sent.get(timeout=1)
            assert fresh["input"] == messages and "previous_response_id" not in fresh
            old.answer(missed, "late")
            old.answer(active, "peer")
            new.answer(fresh, "recovered")
            assert retry.result(2)[0]["choices"][0]["delta"]["content"] == "recovered"
            assert peer.result(2)[-2]["choices"][0]["delta"]["content"] == "peer"
            assert old.closed and not new.closed
    finally:
        provider.close()


def test_evicted_previous_response_retries_full_input_then_compaction_starts_a_new_lane():
    provider, endpoint, request = model()

    def worker():
        with provider.worker_session():
            start = [{"role": "user", "content": "one"}]
            list(request(start, [], None))
            list(
                request(
                    [*start, {"role": "assistant", "content": "reply"}, {"role": "user", "content": "more"}],
                    [],
                    None,
                )
            )
            list(request([{"role": "user", "content": "compressed"}], [], None))

    try:
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(worker)
            sock = endpoint.connections.get(timeout=3)
            sock.answer(sock.sent.get(timeout=3), "reply")
            follow = sock.sent.get(timeout=3)
            sock.emit(follow, "error", error={"code": "previous_response_not_found"})
            replay = sock.sent.get(timeout=3)
            assert len(replay["input"]) == 3 and "previous_response_id" not in replay
            sock.answer(replay, "again")
            compacted = sock.sent.get(timeout=3)
            assert "previous_response_id" not in compacted
            assert compacted["stream_id"] != replay["stream_id"]
            sock.answer(compacted, "done")
            task.result(timeout=3)
    finally:
        provider.inner.close()


def test_concurrent_failed_handshakes_do_not_serialize_six_timeouts_or_charge_generation(tmp_path):
    from forchat.pricing import Price, Pricing
    from forchat.run_spend import RunSpend

    provider, endpoint, request = model()
    attempts = []

    @contextmanager
    def offline(**options):
        attempts.append(options)
        raise ConnectionRefusedError()
        yield

    endpoint.connect = offline
    (tmp_path / "model-budget.json").write_text(
        json.dumps({"limit": 2.0, "opening": 0.10, "key": "openai:gpt-6.2-sol", "per_request": 0.15}),
        encoding="utf-8",
    )
    budget = RunSpend.load(tmp_path, Pricing({"gpt-6.2-sol": Price(2, 10)}))
    gate = threading.Barrier(6)

    def attempt():
        gate.wait(5)
        with provider.worker_session(), pytest.raises(ModelConnectionLost):
            target = SimpleNamespace(key="openai:gpt-6.2-sol", model="gpt-6.2-sol")
            list(budget.run(target, lambda: request([{"role": "user", "content": "test"}], [], None), None))

    try:
        with ThreadPoolExecutor(6) as pool:
            for f in [pool.submit(attempt) for _ in range(6)]:
                f.result(5)
        assert len(attempts) == 1
        assert budget.spent == 0.10
    finally:
        provider.close()


def test_handshake_denial_is_terminal_but_not_a_paid_request(tmp_path):
    from forchat.pricing import Price, Pricing
    from forchat.run_spend import RunSpend

    provider, endpoint, request = model()

    def unauthorized(**options):
        exc = RuntimeError("do not include credentials in errors")
        exc.response = SimpleNamespace(status_code=401)
        raise exc

    endpoint.connect = unauthorized
    (tmp_path / "model-budget.json").write_text(
        json.dumps({"limit": 60, "opening": 4.11, "key": "openai:gpt-6.2-sol", "per_request": 5}),
        encoding="utf8",
    )
    budget = RunSpend.load(tmp_path, Pricing({"gpt-6.2-sol": Price(2, 10)}))
    target = SimpleNamespace(key="openai:gpt-6.2-sol", model="gpt-6.2-sol")
    try:
        with provider.worker_session(), pytest.raises(ModelStreamError, match="未授权") as error:
            list(budget.run(target, lambda: request([{"role": "user", "content": "test"}], [], None), None))
        assert not isinstance(error.value, ModelConnectionLost)
        assert budget.spent == 4.11
    finally:
        provider.close()


@pytest.mark.parametrize("global_error", [True, False])
def test_explicit_request_denial_is_terminal_even_without_lane(tmp_path, global_error):
    from forchat.pricing import Price, Pricing
    from forchat.run_spend import RunSpend

    provider, endpoint, request = model()
    target = SimpleNamespace(key="openai:gpt-6.2-sol", model="gpt-6.2-sol")
    cfg = {"limit": 10, "opening": 1.25, "key": target.key, "per_request": 1}
    guard = RunSpend(tmp_path, Pricing({target.model: Price(2, 10)}), cfg)
    try:
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(lambda: list(guard.run(target, lambda: request([], [], None), None)))
            sock = endpoint.connections.get(timeout=3)
            req = sock.sent.get(timeout=3)
            packet = {"type": "error", "error": {"code": "invalid_request_error", "message": "private"}}
            if not global_error:
                packet["stream_id"] = req["stream_id"]
            sock.incoming.put(packet)
            with pytest.raises(ModelStreamError, match="invalid_request_error") as error:
                pending.result(timeout=2)
            assert "private" not in str(error.value)
            assert not isinstance(error.value, ModelConnectionLost)
        assert guard.spent == 1.25
    finally:
        provider.close()


def test_handshake_throttle_is_an_unbilled_retry_instead_of_a_connection_outage():
    from forchat.primitives.retry_policy import connection_lost
    from forchat.primitives.runtime_errors import RetryableModelStreamError

    provider, endpoint, request = model()

    def throttled(**options):
        error = RuntimeError("private diagnostics")
        error.response = SimpleNamespace(status_code=429)
        raise error

    endpoint.connect = throttled
    try:
        with pytest.raises(RetryableModelStreamError) as failure:
            list(request([{"role":"user","content":"retry"}],[],None))
        assert not connection_lost(failure.value)
        assert failure.value.not_submitted and "private" not in str(failure.value)
    finally:
        provider.close()


@pytest.mark.parametrize("partial", [False, True])
def test_failed_response_preserves_complete_usage_or_holds_unknown_amount(tmp_path, partial):
    from forchat.pricing import Price, Pricing
    from forchat.run_spend import RunSpend

    provider, endpoint, request = model()
    target = SimpleNamespace(key="openai:gpt-6.2-sol", model="gpt-6.2-sol")
    cfg = {"limit": 10, "opening": 1, "key": target.key, "per_request": 2}
    guard = RunSpend(tmp_path, Pricing({target.model: Price(2, 10)}), cfg)
    counters = {"input_tokens": 100000}
    if not partial:
        counters["output_tokens"] = 5000
    chunks = []
    try:
        with ThreadPoolExecutor(1) as pool:
            work = guard.run(target, lambda: request([], [], None), None)
            pending = pool.submit(chunks.extend, work)
            sock = endpoint.connections.get(timeout=3)
            sock.emit(sock.sent.get(timeout=2), "response.failed",
                      response={"error": {"code": "server_error"}, "usage": counters})
            with pytest.raises(ModelConnectionLost):
                pending.result(timeout=2)
        assert guard.spent == (3 if partial else 1.25)
        if not partial:
            assert chunks[-1]["usage"]["completion_tokens"] == 5000
            assert not chunks[-1]["choices"]
    finally:
        provider.close()
