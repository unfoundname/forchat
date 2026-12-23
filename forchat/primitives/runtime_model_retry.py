"""Retry uncommitted model attempts in the same logical Worker round."""

import threading
import time

from ..model_actions import OutputOptions, output_options
from .retry_policy import request_retry, retry_delay
from .runtime_errors import IncompleteModelStream, ModelConnectionLost
from .runtime_pause import wait_for_control
from .runtime_resources import active_model


class _ConnectionGate:
    """All Workers on a route share a cooldown and one real recovery request."""

    def __init__(self, route):
        self.route = route
        self.cv = threading.Condition()
        self.offline_at = None
        self.next_try = 0
        self.failures = 0
        self.probe = None
        self.epoch = 0

    def enter(self, runtime, worker, messages):
        suspended = False
        try:
            while True:
                if runtime._worker_interrupt_reason(worker):
                    raise ModelConnectionLost("停止等待模型连接")
                wait_for_control(runtime, worker, messages)
                if runtime._worker_interrupt_reason(worker):
                    raise ModelConnectionLost("停止等待模型连接")
                with self.cv:
                    if self.offline_at is None:
                        return self.epoch
                    if not suspended:
                        runtime._charge_worker_wall(worker)
                        worker.wall_charge_at = None
                        suspended = True
                    if self.probe is None and time.monotonic() >= self.next_try:
                        self.probe = worker.id
                        return self.epoch
                    self.cv.wait(0.2)
                runtime._beat(worker.id)
        finally:
            if suspended:
                worker.wall_charge_at = time.time()

    def finish(self, runtime, worker, epoch, offline, received):
        with self.cv:
            if epoch != self.epoch:
                return
            now = time.monotonic()
            if offline:
                if self.offline_at is None:
                    self.offline_at = now
                    runtime.log.append("model_disconnected", worker_id=worker.id, route=self.route)
                elif self.probe != worker.id:
                    return
                self.failures += 1
                self.next_try = now + retry_delay(self.failures)
            elif self.probe != worker.id:
                return
            elif received and self.offline_at is not None:
                runtime.log.append(
                    "model_reconnected",
                    worker_id=worker.id,
                    route=self.route,
                    seconds=round(now - self.offline_at, 3),
                    attempts=self.failures,
                )
                self.offline_at = None
                self.failures = 0
            # A denied, cancelled or unaffordable probe frees the slot without
            # claiming that connectivity has recovered.
            # Requests on the old connection can finish in arbitrary order.
            self.epoch += 1
            self.probe = None
            self.cv.notify_all()


def stream_round_with_retry(runtime, worker, template, messages, round_number, *, direct_retry=False):
    model = active_model(runtime, worker)
    route = getattr(model, "key", None) or runtime.model
    with runtime._lock:
        gate = runtime._connection_gates.setdefault(route, _ConnectionGate(route))
    attempt = ordinary = 0
    while True:
        epoch = gate.enter(runtime, worker, messages)
        lost = False
        received = False
        token = output_options.set(OutputOptions(direct_retry=direct_retry))
        try:
            result = runtime._stream_round(worker, template, messages, round_number)
            received = not runtime._worker_interrupt_reason(worker)
            return result
        except Exception as exc:
            # Live chat may already have published fragments to a caller which
            # cannot roll them back. Heavy commits its response only at round end.
            published_fragments = runtime.on_delta is not None and (
                isinstance(exc, IncompleteModelStream) or bool(runtime._live_outputs.get(worker.id))
            )
            decision = request_retry(exc, published=published_fragments,
                                     cancelled=runtime._worker_interrupt_reason(worker))
            if decision == "stop":
                raise
            lost = decision == "reconnect"
            if not lost:
                ordinary += 1
            runtime.log.append(
                "worker_transient_retry",
                worker_id=worker.id,
                delivery=worker.delivery,
                round=round_number,
                attempt=attempt + 1,
                error=f"{type(exc).__name__}: {exc}",
            )
            attempt += 1
            if not lost:
                end = time.monotonic() + retry_delay(ordinary)
                while (remaining := end - time.monotonic()) > 0:
                    if runtime._worker_interrupt_reason(worker):
                        raise
                    runtime._beat(worker.id)
                    time.sleep(min(remaining, 0.2))
        finally:
            output_options.reset(token)
            gate.finish(runtime, worker, epoch, lost, received)
