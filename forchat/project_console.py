"""Desktop PowerShell tabs and their supervised background tasks, scoped to a bound project."""

from __future__ import annotations

from pathlib import Path
from threading import Condition

from .console_channel import _BUSY, ConsoleChannel, ConsoleConflict
from .service_processes import Source
from .worker_space import WorkerSpace
from .worker_terminal import WorkerChannel


class ProjectConsole:
    """Live state belongs to the sidecar; renderer mounts and project switches do not own shells."""

    def __init__(self, root: Path, project: str, services, *, terminal_provider=None):
        self.terminal_provider = terminal_provider or (lambda: None)
        self.project = project
        self.services = services
        self.root = root
        self.changed = Condition()
        self.channels: dict[str, ConsoleChannel] = {}
        self.spaces: dict[str, WorkerSpace] = {}
        self.serial = self.revision = 0
        self.closed = False
        self._new()

    def notify(self):
        self.revision += 1
        self.changed.notify_all()

    def _new(self) -> ConsoleChannel:
        self.serial += 1
        tab = ConsoleChannel(self, self.root, "")
        tab.name = tab.shell.provider.metadata["label"] + " " + str(self.serial)
        self.channels[tab.id] = tab
        return tab

    def register(self, runtime, worker):
        space = WorkerSpace.live(self, runtime, worker)
        with self.changed:
            if self.closed:
                return None
            for old in self.spaces.values():
                if old.run == space.run and old.worker == space.worker:
                    old.current = False
            self.spaces[space.id] = space
            self.notify()
        return space

    def restore(self, tasks, run):
        with self.changed:
            if any(item.run == run for item in self.spaces.values()):
                return False
        restored = list(WorkerSpace.history(self, tasks, run))
        with self.changed:
            if self.closed or any(item.run == run for item in self.spaces.values()):
                return False
            for space in restored:
                self.spaces[space.id] = space
            self.prune_terminals()
            self.notify()
        return bool(restored)

    def space(self, key):
        with self.changed:
            if self.closed or key not in self.spaces:
                raise LookupError("该 Worker 工作区不存在或已过期。")
            return self.spaces[key]

    def worker_spaces(self):
        with self.changed:
            return [space.summary() for space in self.spaces.values()]

    def attach_worker(self, run_id, worker, shell, *, space=None):
        with self.changed:
            if self.closed:
                return None
            channel = WorkerChannel(self, run_id, worker, shell)
            if space:
                channel.id = space.id
                channel.base = space.root()
            self.channels[channel.id] = channel
            self.notify()
            return channel

    def worker_terminals(self):
        with self.changed:
            return [c.identity() for c in self.channels.values() if isinstance(c, WorkerChannel)]

    def prune_terminals(self):
        ended = [c.id for c in self.channels.values() if isinstance(c, WorkerChannel) and c.control == "finished"]
        for key in ended[:-24]:
            self.channels.pop(key)
        finished = [key for key, space in self.spaces.items() if space.closed and key not in self.channels]
        for key in finished[:-24]:
            self.spaces.pop(key)

    def close(self):
        with self.changed:
            self.closed = True
            channels = list(self.channels.values())
            self.channels.clear()
            self.spaces.clear()
            self.notify()
        for channel in channels:
            channel.close()

    def _get(self, identity) -> ConsoleChannel:
        if not isinstance(identity, str) or identity not in self.channels:
            raise LookupError("此终端或后台任务已关闭。")
        return self.channels[identity]

    def perform(self, data):
        operation = data.get("action")
        allowed = {
            "new": set(),
            "run": {"id", "command"},
            "input": {"id", "text", "generation"},
            "interrupt": {"id", "generation"},
            "clear": {"id"},
            "close": {"id", "generation"},
            "background": {"id", "command", "name"},
            "restart": {"id", "generation"},
            "stopChild": {"id", "generation", "child"},
            "takeOver": {"id", "generation"},
            "release": {"id", "generation"},
        }
        if (
            not isinstance(operation, str)
            or operation not in allowed
            or set(data) - ({"generation"} if operation in ("run", "clear") else set())
            != allowed[operation] | {"action"}
        ):
            raise ValueError("无效的终端操作或参数。")
        with self.changed:
            if self.closed:
                raise ConsoleConflict("终端服务已关闭。")
            if operation == "new":
                channel = self._new()
            else:
                channel = self._get(data["id"])
            if "generation" in data and (
                type(data["generation"]) is not int or data["generation"] != channel.generation
            ):
                raise ConsoleConflict("终端已开始另一条命令，请核对后再操作。")
            if isinstance(channel, WorkerChannel):
                channel.authorize(operation, data.get("generation"))
            elif operation in ("takeOver", "release"):
                raise ValueError("只能接管 Worker 的终端。")
            job = channel.script is not None
            if operation in ("run", "background") and job:
                raise ValueError("请从终端运行新命令。")
            if operation == "run":
                channel.start(data["command"])
            elif operation == "background":
                name = data["name"]
                if not isinstance(name, str) or len(name) > 96 or not name.strip():
                    raise ValueError("请输入简短的后台任务名。")
                channel = ConsoleChannel(
                    self,
                    channel.cwd,
                    name.strip(),
                    script=data["command"],
                    environment=channel.shell.environment, provider=channel.shell.provider,
                )
                channel.start(data["command"])
                self.channels[channel.id] = channel
            elif operation == "input":
                if (
                    not isinstance(data["text"], str)
                    or len(data["text"]) > 4096
                    or "\x00" in data["text"]
                    or channel.state != "running"
                ):
                    raise ValueError("当前不能输入，或输入内容过长。")
                channel.shell.send_input(data["text"])
            elif operation == "interrupt":
                channel.interrupt()
            elif operation == "stopChild":
                if job or channel.state in _BUSY or not isinstance(data["child"], str):
                    raise ConsoleConflict("此任务仍在执行，请使用中断或停止。")
                channel.shell.stop_child(data["child"])
            elif operation == "restart":
                if not job:
                    raise ValueError("请在进程管理中重启后台任务。")
                if channel.state == "running":
                    channel.interrupt()
                if not self.changed.wait_for(lambda: channel.state not in _BUSY, timeout=6):
                    raise ConsoleConflict("上一进程仍未退出，本次未重新启动。")
                if self.closed or self.channels.get(channel.id) is not channel:
                    raise ConsoleConflict("任务状态已经改变。")
                new = ConsoleChannel(
                    self, channel.base, channel.name, script=channel.script, environment=channel.initial_env,
                    provider=channel.shell.provider,
                )
                new.id, new.generation = channel.id, channel.generation
                self.channels[new.id] = channel = new
                channel.start(channel.script)
            elif operation == "clear":
                channel.lines.clear()
                channel.size = 0
                channel.order += 1
            elif operation == "close":
                self.channels.pop(channel.id)
                channel.close()
                if not any(item.script is None and not item.attached for item in self.channels.values()):
                    self._new()
            self.notify()
            result = channel.brief()
        if operation not in {"input", "clear"}:
            self.services.wake()
        return result

    def owns_process(self, space, process):
        with self.changed:
            channel = self.channels.get(space)
            return bool(channel and channel.shell and channel.shell.process is process)

    def sources(self):
        with self.changed:
            for channel in self.channels.values():
                if channel.attached:
                    continue
                proc = channel.shell.process
                if proc and channel.state not in _BUSY and proc.poll() is not None:
                    channel.shell.reset()
                    channel.write("info", "PowerShell 已退出，已清理其子进程。下条命令将新建会话。\n")
            return [Source(self.project, "terminal" if channel.script is None else "background",
                           channel.name, proc, channel=channel.id)
                    for channel in self.channels.values()
                    if not channel.attached and (proc := channel.shell.process) is not None]

    def stop_service(self, listener):
        source = listener.source
        with self.changed:
            channel = self.channels.get(source.channel)
            if channel is None or channel.shell.process is not source.process:
                raise ConsoleConflict("服务已经退出或重新启动。")
            if source.kind == "background":
                channel.interrupt()
            elif listener.stops_shell:
                if channel.state in _BUSY:
                    channel.state = "stopping"
                    channel.shell.terminate()
                else:
                    channel.shell.reset()
                    channel.write("info", "已结束直接监听端口的 PowerShell。下条命令会打开新会话。\n")
            else:
                channel.shell.stop_child(listener.leader["key"])
            self.notify()

    def snapshot(self, selected=None, *, space=None):
        with self.changed:
            if self.closed:
                raise ConsoleConflict("终端服务已关闭。")
            target = self.channels.get(space) if space else self.channels.get(selected) or next(
                c for c in self.channels.values() if c.script is None and not c.attached
            )
            rows = [channel.brief() for channel in self.channels.values() if not space or channel.id == space]
            state = {
                "channels": rows,
                "selected": target.id if target else space,
                "log": target.log_id if target else space,
                "history": list(target.history) if target else [],
                "firstSeq": target.lines[0]["seq"] if target and target.lines else 0,
                "lines": list(target.lines) if target else [],
                "revision": self.revision,
            }
        state.update(self.services.view(self.project, rows, space))
        return state
