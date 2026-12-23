"""Run maintenance tasks against a project's most recent independently accepted version."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from time import monotonic
from uuid import uuid4

from .input_snapshot import freeze_input_tree, tree_sha256
from .primitives import EventLog
from .primitives.store import execution_lock
from .primitives.worker_events import project_worker_events
from .project_input import excluded_input_name, freeze_project, input_filter
from .project_retry import (
    batch_archive_result,
    initial_base_unavailable,
    read_attempt,
    record_rejection,
    save_attempt,
)
from .project_state import read_project_state
from .project_state import write_project_state as _write
from .project_task_review import reviewed_candidate
from .project_task_workflow import (
    WORKFLOW,
    load_project_task_workflow,
    pin_part_check_scope,
    project_task_workflow,
    run_part,
    workflow_digest,
)
from .project_versions import (
    MAINTENANCE_RUN,
    frozen_version_source,
    prepare_version_record,
    recover_version_history,
    store_version_proof,
    version_record,
)
from .project_work import ProjectWork
from .project_working_directory import claim_project_directory
from .run_batch import RunBatch, _execution_lock

_PROJECT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")


class ProjectTasks:
    """Persist explicit directory bindings and frozen versions beside project sessions."""

    batch_archive_result = batch_archive_result

    def __init__(self, manager, sessions):
        self.manager = manager
        self.sessions = sessions
        self.root = (sessions.root / "project-tasks").resolve()
        self._locks = defaultdict(RLock)
        self._archive_retry_at: dict[str, float] = {}
        self.work = ProjectWork(self, _write)

    def _directory(self, project_id: str) -> Path:
        if not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id):
            raise ValueError("无效的项目 ID")
        return self.root / project_id

    def _project(self, project_id: str) -> dict:
        project = next((item for item in self.sessions.list_projects() if item["id"] == project_id), None)
        if project is None:
            raise ValueError("项目不存在")
        return project

    def _state(self, directory: Path) -> dict | None:
        return read_project_state(directory / "binding.json")

    @contextmanager
    def _transaction(self, directory: Path):
        with self._locks[directory.name]:
            directory.mkdir(parents=True, exist_ok=True)
            if directory.resolve() != directory:
                raise ValueError("项目状态目录不能经过链接")
            with execution_lock(directory):
                yield

    def _version_history(self, directory: Path, state: dict) -> list[dict]:
        if "versions" not in state:
            state["versions"] = recover_version_history(state, directory, self.manager.runs_root.resolve())
        return state["versions"]

    def _recover_finished(self, directory: Path, state: dict) -> dict:
        """Commit a completed run whose launcher exited before the project callback."""
        active = state.get("active_run_id")
        if not isinstance(active, str) or not MAINTENANCE_RUN.fullmatch(active):
            return state
        if self.manager._queued_state(active) is not None or monotonic() < self._archive_retry_at.get(active, 0):
            return state
        status = self.manager.status(active)
        if not status or status.get("alive") or status.get("finished") is False or status.get("status") == "running":
            return state
        try:
            with self._transaction(directory):
                self._finish_locked(directory, self.manager.runs_root / active)
        except (OSError, RuntimeError):
            # Keep the previous project state available until recovery can be retried.
            pass
        return self._state(directory) or state

    def versions(self, project_id: str) -> list[dict]:
        directory = self._directory(project_id)
        state = self._resolve_batch_start(directory, self._state(directory))
        if state is None:
            return []
        state = self._recover_finished(directory, state)
        if state.get("accepted_run_id") and "versions" not in state:
            try:
                with self._transaction(directory):
                    state = self._state(directory) or {}
                    if "versions" not in state and state.get("accepted_run_id"):
                        self._version_history(directory, state)
                        _write(directory / "binding.json", state)
            except RuntimeError:
                # Another process holds the project or run lease. Show the last committed history.
                state = self._state(directory) or {}
        return self._version_history(directory, state)

    def accepted_version(self, project_id: str, version_id: str) -> tuple[Path, dict]:
        """Resolve and reverify the exact accepted snapshot before launch or deployment."""
        directory = self._directory(project_id)
        self._project(project_id)
        snapshot, version = self._version_source(directory, {"versions": self.versions(project_id)}, version_id)
        if tree_sha256(snapshot) != version["accepted_sha256"]:
            raise ValueError("已验收的项目快照与登记的哈希不匹配")
        return snapshot, version

    @staticmethod
    def _version_source(directory: Path, state: dict, version_id: str) -> tuple[Path, dict]:
        version = version_record(state, version_id)
        if (snapshot := frozen_version_source(directory, version_id)) is None:
            raise ValueError("已验收的项目快照不可读取")
        return snapshot, version

    def binding(self, project_id: str) -> dict | None:
        try:
            directory = self._directory(project_id)
        except ValueError:
            return None
        state = self._state(directory)
        if state is None or not (state.get("source") or state.get("accepted_run_id")):
            return None
        state = self._recover_finished(directory, state)
        binding = {key: state.get(key) for key in (
            "source", "accepted_run_id", "accepted_sha256", "accepted_reviewer_id",
            "active_run_id", "last_rejection",
        )}
        # An unfinished journal can outlive the process which owned it.
        if active := binding["active_run_id"]:
            if active not in self._archive_retry_at and not (self.manager.status(active) or {}).get("alive"):
                binding["active_run_id"] = None
        return binding

    def source_path(self, source: str, *, allow_new: bool = False) -> Path:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("请选择项目的本地工作目录")
        supplied = Path(source.strip()).expanduser()
        local = supplied.resolve()
        locations = (self.manager.runs_root.resolve(), self.sessions.root.resolve())
        is_new = allow_new and not local.exists() and local.parent.is_dir()
        if (not supplied.is_absolute() or supplied != local or not (local.is_dir() or is_new) or local == local.parent
                or excluded_input_name(local.name) or any(local.is_relative_to(path) for path in locations)):
            raise ValueError("请选择一个普通的本地项目目录")
        return local

    def _bind_source(self, directory: Path, local: Path) -> None:
        state = self._state(directory)
        if state is None or not state.get("source"):
            _write(directory / "binding.json", {"requests": {}, **(state or {}), "source": str(local)})
        elif Path(state["source"]) != local:
            raise ValueError("这个项目已绑定到另一个本地目录")

    def bind(self, project_id: str, source: str) -> dict:
        directory = self._directory(project_id)
        self._project(project_id)
        local = self.source_path(source)
        with self._transaction(directory):
            self._bind_source(directory, local)
        return self.binding(project_id)

    def claim_batch(self, batch_id: str, manifest_sha256: str, project_ids: list[str]) -> None:
        """Reserve an explicit Dot publication batch for its newly registered projects."""
        owner = {"dot_batch_id": batch_id, "dot_manifest_sha256": manifest_sha256}
        directories = [self._directory(project_id) for project_id in sorted(project_ids)]
        with ExitStack() as stack:
            for directory in directories:
                stack.enter_context(self._transaction(directory))
            for directory in directories:
                self._project(directory.name)
                state = self._state(directory)
                if state is not None and (state.get("source") or any(state.get(key) != value for key, value in owner.items())):
                    raise ValueError("新项目批次不能覆盖已有的项目来源")
            for directory in directories:
                if self._state(directory) is None:
                    _write(directory / "binding.json", {"requests": {}, **owner})

    def _resolve_batch_start(self, directory: Path, state: dict | None) -> dict | None:
        if not state or not state.get("dot_batch_id") or state.get("source") or state.get("accepted_run_id"):
            return state
        batch_id = state["dot_batch_id"]
        try:
            candidate = RunBatch(self.manager).publication_attempt(batch_id, directory.name, state["dot_manifest_sha256"])
            if candidate is not None:
                identity = candidate[0].name
                if (identity != state.get("batch_checked_run_id") and self.manager._queued_state(identity) is None
                        and monotonic() >= self._archive_retry_at.get(identity, 0)):
                    self.accept_batch_version(directory.name, batch_id, identity)
                    return self._state(directory)
        except (OSError, RuntimeError, ValueError):
            # Existing committed project state is usable while the batch lease resolves.
            pass
        return state

    def accept_batch_version(self, project_id: str, batch_id: str, run_id: str) -> None:
        directory = self._directory(project_id)
        state = self._state(directory)
        if not self._owns_open_batch(state, batch_id, run_id):
            return
        with self._transaction(directory):
            state = self._state(directory)
            if not self._owns_open_batch(state, batch_id, run_id):
                return
            if monotonic() < self._archive_retry_at.get(run_id, 0):
                return
            candidate = RunBatch(self.manager).publication_attempt(batch_id, project_id, state["dot_manifest_sha256"], run_id)
            if candidate is None:
                return
            run, publication = candidate
            if run.resolve().parent != self.manager.runs_root.resolve() or run.is_symlink() or not run.is_dir():
                return
            with _execution_lock(run):
                try:
                    view = project_worker_events(EventLog.iter_existing(run, require_complete=True))
                    if not view.finished:
                        return
                    terminal = RunBatch.terminal_result(run, view.finished["status"], publication, view)
                    if terminal["status"] == "done" and (proof := terminal.get("proof")):
                        expected = {**proof["files"], proof["manifest"]: proof["manifest_sha256"]}
                        handoff = view.workers[proof["worker_id"]]["created"]["dispatch_preflight"]
                        self._publish(directory, run, state, proof["verification_worker_id"], expected,
                                      finished_at=view.finished.get("ts") or 0,
                                      publication=proof, receipt=handoff["check_receipt_state"])
                except OSError:
                    self._archive_retry_at[run.name] = monotonic() + 5
                    return
                except (RuntimeError, ValueError) as exc:
                    state["last_rejection"] = {"run_id": run_id, "reason": str(exc)}
                self._archive_retry_at.pop(run.name, None)
                state["batch_checked_run_id"] = run_id
                self._commit_archive_state(directory, state, run_id)

    @staticmethod
    def _owns_open_batch(state, batch_id, run_id) -> bool:
        return bool(state and state.get("dot_batch_id") == batch_id and not state.get("source")
                    and not state.get("accepted_run_id") and state.get("batch_checked_run_id") != run_id)

    def _finish(self, project_id: str, run: Path) -> None:
        directory = self._directory(project_id)
        with self._transaction(directory):
            self._finish_locked(directory, run)
        self.work.drain(project_id)

    def _restore_run_link(self, directory: Path, state: dict, run_id: str) -> None:
        session = self.sessions.get(state.get("session_id") or "", materialize_messages=False)
        if session is None or session["project_id"] != directory.name:
            return
        if run_id in session["run_ids"] and any(brief.get("run_id") == run_id for brief in session["briefs"]):
            return
        attempt = read_attempt(directory, directory.name, run_id)
        if isinstance(goal := attempt.get("goal"), str) and goal.strip():
            workflow = (attempt.get("workflow_id") or WORKFLOW) if state.get("active_run_id") == run_id else None
            self.sessions.attach_run(session["id"], run_id, brief=(attempt.get("title") or goal, goal), workflow_id=workflow)

    def _finish_locked(self, directory: Path, run: Path) -> None:
        state = self._state(directory)
        if state is None or state.get("active_run_id") != run.name:
            return
        if monotonic() < self._archive_retry_at.get(run.name, 0):
            return
        with _execution_lock(run):
            if (run / "workflow.json").is_file():
                self._restore_run_link(directory, state, run.name)
            part_id = (state.get("active_base") or {}).get("part_id")
            if part_id is None:
                part_id = read_attempt(directory, directory.name, run.name).get("part_id")
            if part_id is None:
                try:
                    reviewer, expected, finished_at, receipt = reviewed_candidate(run)
                    self._publish(directory, run, state, reviewer, expected, finished_at=finished_at, receipt=receipt)
                except OSError:
                    self._archive_retry_at[run.name] = monotonic() + 5
                    return
                except (RuntimeError, ValueError) as exc:
                    state["last_rejection"] = {"run_id": run.name, "reason": str(exc)}
            self._archive_retry_at.pop(run.name, None)
            state["active_run_id"] = None
            state.pop("active_base", None)
            self._commit_archive_state(directory, state, run.name)

    def _commit_archive_state(self, directory: Path, state: dict, run_id: str) -> None:
        try:
            rejection = state.get("last_rejection")
            if rejection and rejection.get("run_id") == run_id:
                # Preserve the per-run explanation before the project releases the pending run.
                record_rejection(directory, directory.name, run_id, rejection["reason"])
            _write(directory / "binding.json", state)
        except OSError:
            self._archive_retry_at[run_id] = monotonic() + 5

    def _publish(self, directory, run, state, reviewer, expected, *, finished_at, publication=None, receipt=None) -> None:
        history = self._version_history(directory, state)
        number = 1 + max((version["number"] for version in history), default=0)
        graph = self.manager.graph(run.name, timeline=True) or {}
        record = prepare_version_record(directory, run, graph, state.get("active_base", {}),
                                        reviewer=reviewer, expected=expected, number=number,
                                        finished_at=finished_at, receipt=receipt)
        if publication is not None:
            record["publication"] = publication
        store_version_proof(directory, run, record, expected, finished_at, project_state=state)
        history.append(record)
        state.update(accepted_run_id=run.name, accepted_sha256=record["accepted_sha256"],
                     accepted_reviewer_id=reviewer, last_rejection=None)

    def _is_unstarted_claim(self, directory: Path, state: dict, run_id: str) -> bool:
        if state.get("active_run_id") != run_id or not MAINTENANCE_RUN.fullmatch(run_id):
            return False
        run = self.manager.runs_root / run_id
        if run.exists() or run.is_symlink():
            return False
        session_id = state.get("session_id")
        session = self.sessions.get(session_id, materialize_messages=False) if session_id else None
        return bool(session and session["project_id"] == directory.name and run_id not in session["run_ids"])

    def submit(self, project_id: str, goal: str, *, title: str | None = None,
               prepare: Callable[[Path], str] | None = None, request_id: str | None = None,
               task_input: dict | None = None, retry_of: str | None = None,
               base_run_id: str | None = None, expected_empty_base: bool = False,
               workflow_id: str | None = None, expected_base_sha256: str | None = None,
               part_id: str | None = None, base_mode: str | None = None, fresh: bool = False,
               expected_workflow: str | None = None) -> dict:
        directory = self._directory(project_id)
        project = self._project(project_id)
        if project.get("archived"):
            raise ValueError("请先恢复已归档的项目")
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("请填写本轮任务")
        if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 120):
            raise ValueError("无效的项目任务请求 ID")
        if base_run_id is not None and (expected_empty_base or not isinstance(base_run_id, str) or not base_run_id):
            raise ValueError("请选择一个有效的起始版本")
        if base_mode is not None and (base_mode != "working-directory" or base_run_id is not None):
            raise ValueError("当前工作目录不能同时指定历史版本")
        workflow = project_task_workflow(workflow_id)["id"]

        self._resolve_batch_start(directory, self._state(directory))
        with self._transaction(directory):
            state = self._state(directory)
            if state is None or not (state.get("source") or state.get("accepted_run_id")):
                raise ValueError("请先绑定项目目录，或等初次交付验收通过")
            claim = None
            if request_id and (previous := state["requests"].get(request_id)):
                if (previous.get("workflow_id") or WORKFLOW) != workflow or previous.get("part_id") != part_id:
                    raise ValueError("此任务请求已绑定另一运行范围，请重新确认")
                status = self.manager.status(previous["id"]) or {}
                if status:
                    self._restore_run_link(directory, state, previous["id"])
                if status or not self._is_unstarted_claim(directory, state, previous["id"]):
                    return {**previous, "status": status.get("status", "interrupted")}
                claim = previous
            if (active := state.get("active_run_id")) and claim is None:
                current = self.manager.status(active) or {}
                if current.get("alive"):
                    raise ValueError("这个项目已有正在运行的任务，请等待本轮验收")
                self._finish_locked(directory, self.manager.runs_root / active)
                state = self._state(directory)
                if state.get("active_run_id") == active:
                    raise RuntimeError("项目版本正在等待重新归档")

            if retry_of and any(row["run_id"] == retry_of for row in self._version_history(directory, state)):
                raise ValueError("此运行已经验收通过，可以从已验收版本提交新任务")

            package, definition = load_project_task_workflow(self.manager, workflow)
            definition, part = run_part(definition, part_id)
            workflow_sha256 = workflow_digest(definition)
            if expected_workflow is not None and expected_workflow != workflow_sha256:
                raise ValueError("工作流已修订，请核对提议后重新保存")
            if base_mode == "working-directory" and not state.get("source"):
                raise ValueError("此项目未绑定工作目录")
            if base_mode is None and initial_base_unavailable(expected_empty_base, state.get("accepted_run_id")):
                raise ValueError("项目已经产生验收版本，请重新确认任务的起点")
            # Old UI requests pinned an exact initial input (including on retry).
            use_directory = base_mode == "working-directory" or not expected_empty_base
            live = self.source_path(state["source"]) if use_directory and state.get("source") and base_run_id is None else None
            if fresh and (not live or base_mode != "working-directory" or claim or retry_of):
                raise ValueError("从零测试需要新任务和已绑定的项目工作目录")
            base = None if live else (base_run_id or state.get("accepted_run_id"))
            pinned_base = {"base_run_id": base_run_id, "expected_empty_base": expected_empty_base}
            if live:
                pinned_base["base_mode"] = "working-directory"
            recorded_run = claim["id"] if claim is not None else retry_of
            attempt = read_attempt(directory, project_id, recorded_run) if recorded_run else {}
            if claim is not None:
                requested = (goal.strip(), title, task_input, retry_of, pinned_base, workflow, part_id)
                recorded = tuple(attempt.get(key) for key in
                                 ("goal", "title", "task_input", "retry_of", "pinned_base"))
                recorded += (attempt.get("workflow_id") or WORKFLOW, attempt.get("part_id"))
                if requested != recorded or base != claim["base_run_id"]:
                    raise ValueError("此任务请求已绑定另一份确认内容，请重新确认")
            previous_workflow = attempt.get("workflow_sha256")
            if previous_workflow is not None and previous_workflow != workflow_sha256:
                raise ValueError("工作流内容已变化，请重新确认任务")
            with ExitStack() as reservation, TemporaryDirectory(prefix="forchat-project-task-") as temporary:
                seed = Path(temporary).resolve() / "workspace"
                if live:
                    reservation.enter_context(claim_project_directory(directory, live))
                if fresh:
                    from .project_retest import empty_workspace
                    reservation.enter_context(empty_workspace(live, self.manager.runs_root, self.sessions.root))
                if live:
                    # Only the task input is staged. The user's files and Git index remain in place.
                    seed.mkdir()
                    digest = tree_sha256(live, ignore=input_filter(live, use_git=True))
                elif base:
                    self._version_history(directory, state)
                    source, version = self._version_source(directory, state, base)
                    digest = freeze_input_tree(source, seed, expected=version["accepted_sha256"])
                else:
                    digest = freeze_project(Path(state["source"]), seed)
                if expected_base_sha256 is not None and digest != expected_base_sha256:
                    raise ValueError("任务的起始工作目录已变化，请重新确认")
                task = prepare(seed) if prepare else goal.strip()
                definition, scope_sha256 = pin_part_check_scope(definition, part_id, seed, live)
                origin = f"当前项目工作目录 {live}" if live else (base or "已确认的项目目录快照")
                task += f"\n\n起始版本：{origin} · SHA-256 {digest}。"
                if part:
                    task += f"\n本次运行范围：{part['part_name']}。以此范围开展工作和验收。"
                prepared = task if scope_sha256 is None else task + "\0" + scope_sha256
                prepared_sha256 = sha256(prepared.encode("utf-8")).hexdigest()
                if claim is not None:
                    prior_digest = attempt.get("prepared_sha256")
                    if digest != claim["base_sha256"] or (prior_digest is not None and prior_digest != prepared_sha256):
                        raise ValueError("任务的起始文件或附件已变化，请重新确认")
                return self._launch(directory, project, state, package, seed, task,
                                    goal.strip(), title, request_id, base, digest, task_input, retry_of,
                                    pinned_base, workflow, prepared_sha256, workflow_sha256, definition,
                                    part, working_directory=live, run_id=claim["id"] if claim else None)

    def _launch(self, directory, project, state, package, seed, task, goal, title, request_id, base, digest,
                task_input, retry_of, pinned_base, workflow, prepared_sha256, workflow_sha256, definition,
                part, *, run_id=None, working_directory=None):
        project_id = project["id"]
        session_id = state.get("session_id")
        if session_id is None:
            title_for_session = project_task_workflow(workflow, manager=self.manager)["name"]
            session = self.sessions.create(title_for_session, project_id, project["name"])
            session_id = state["session_id"] = session["id"]
        run_id = run_id or f"{WORKFLOW}-{uuid4().hex[:16]}"
        result = {"id": run_id, "run_dir": str(self.manager.runs_root / run_id),
                  "project_id": project_id, "session_id": session_id,
                  "base_run_id": base, "base_sha256": digest, "workflow_id": workflow, **part}
        state["active_run_id"] = run_id
        state["active_base"] = {"base_run_id": base, "base_sha256": digest, **part}
        if working_directory is not None:
            state["active_base"]["base_mode"] = "working-directory"
        if request_id:
            state["requests"][request_id] = result
        save_attempt(directory, project_id, run_id, goal, title, task_input, retry_of,
                     pinned_base=pinned_base, workflow_id=workflow, prepared_sha256=prepared_sha256,
                     workflow_sha256=workflow_sha256, base_run_id=base, base_sha256=digest, **part)
        _write(directory / "binding.json", state)
        try:
            project_dir = self.source_path(state["source"]) if working_directory is None and state.get("source") else None
            started = self.manager.start_prepared(
                package, seed, task, run_id,
                project_memory=(self.sessions.root, project_id),
                pinned_definition=definition, working_directory=working_directory,
                **({"project_dir": project_dir} if project_dir is not None else {}),
                on_finished=lambda run: self._finish(project_id, run),
            )
        except (OSError, RuntimeError, ValueError):
            state["active_run_id"] = None
            state.pop("active_base", None)
            state["requests"].pop(request_id, None)
            _write(directory / "binding.json", state)
            raise
        self._restore_run_link(directory, state, run_id)
        return {**result, **started}
