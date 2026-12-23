"""Reconcile a coordinator's view once it owns a run's execution lease."""
from __future__ import annotations


def journal_revision(runtime):
    runtime.log._flush_queue()
    while True:
        try:
            return runtime.log.journal_snapshot(runtime.dir)
        except FileNotFoundError:
            continue  # A journal can rotate while an observer is being initialized.


def refresh_durable_state(runtime) -> None:
    """Use normal restore if persisted state has changed outside this Runtime."""
    with runtime._lock:
        if runtime._restore_revision is None or runtime._restore_revision == journal_revision(runtime):
            return
        runtime.workers.clear()
        runtime._restored.clear()
        runtime._interrupted.clear()
        runtime._unstarted_workers.clear()
        runtime._spawn_keys.clear()
        runtime._mailboxes.clear()
        runtime._saved_input_seq.clear()
        runtime._hard_workers.clear()
        runtime._round_limits.clear()
        runtime._beats.clear()
        runtime._seq = runtime._input_seq = 0
        runtime._elapsed_before = 0.0
        runtime.total_tokens = runtime.hard_stop_count = runtime.contract_violation_count = 0
        runtime.total_cost_usd = 0.0
        runtime._first_turn_recovery = None
        runtime._budget_tripped = runtime._hard_stopped = False
        runtime.state = runtime._load_state()
        runtime._restore()
