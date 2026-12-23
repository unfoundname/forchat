"""Project-scoped receiver and the shared lifecycle for SSH and LAN sessions."""

from __future__ import annotations

import re
import secrets
import socket
from contextlib import suppress
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer
from subprocess import PIPE, TimeoutExpired
from tempfile import TemporaryDirectory, TemporaryFile
from threading import BoundedSemaphore, Event, Lock, Thread, Timer
from time import monotonic, time
from uuid import uuid4
from zipfile import BadZipFile

from forchat import exec as processes

from .primitives.store import execution_lock
from .project_deploy_transport import MAX_ARCHIVE, VERSION_ID, pinned_ssh_argv, ssh_problem
from .project_state import read_project_state, write_project_state
from .remote_application import OPERATIONS, ApplicationHost
from .remote_desktop import DesktopConsent
from .remote_lan import LanInvitation, LanTicket
from .remote_wire import _proof, _read, _record, _send, _valid_proof, connect_stream

_CODE = re.compile(r"FCR1\.([0-9]{1,5})\.([a-f0-9]{32})\.([A-Za-z0-9_-]{43})")


def parse_pairing(code):
    match = _CODE.fullmatch(code) if isinstance(code, str) else None
    if not match or not 1024 <= int(match[1]) <= 65535:
        raise ValueError("请填写接收端生成的完整授权码。")
    return int(match[1]), match[2], match[3]


class Tunnel:
    """Reuse one authenticated stream. Never retry an interrupted mutation."""

    def __init__(self, target, code):
        self.target = target
        self._ticket = code if isinstance(code, LanTicket) else None
        if bool(self._ticket) != (target.get("transport") == "lan"):
            raise ValueError("接收方式不匹配，请重新配对。")
        if self._ticket:
            self.identity, self.secret = code.identity, code.secret
        else:
            self.port, self.identity, self.secret = parse_pairing(code)
        if target["receiverId"] != self.identity:
            raise ValueError("接收端身份与配置不一致。")
        self._mutex = Lock()
        self._closed = Event()
        self._idle = None
        self._process = None
        self._socket = None
        self._input = self._output = None
        self._diagnostics = None

    def _drop(self):
        proc, self._process = self._process, None
        if proc:
            if proc.poll() is None:
                with suppress(OSError):
                    processes.kill_tree(proc)
            with suppress(TimeoutExpired):
                proc.wait(timeout=4)
            processes.release(proc)
        for stream in (self._input, self._output, self._socket):
            if stream:
                with suppress(OSError):
                    stream.close()
        self._socket = self._input = self._output = None
        if self._diagnostics:
            self._diagnostics.close()
            self._diagnostics = None

    @staticmethod
    def _interrupt(proc, channel):
        with suppress(OSError):
            if channel is not None:
                channel.shutdown(socket.SHUT_RDWR)
            elif proc and proc.poll() is None:
                processes.kill_tree(proc)

    def close(self):
        self._closed.set()
        self._interrupt(self._process, self._socket)
        with self._mutex:
            if self._idle:
                self._idle.cancel()
            self._drop()

    def _expire(self, timer):
        with self._mutex:
            if self._idle is timer:
                self._drop()

    def send(self, request, package=None):
        with self._mutex:
            if self._closed.is_set():
                raise ValueError("已解除连接。")
            if self._idle:
                self._idle.cancel()
                self._idle = None
            if self._process and self._process.poll() is not None:
                self._drop()
            try:
                if self._ticket and not self._socket:
                    self._socket = self._ticket.connect(self.target)
                    self._input = self._socket.makefile("rb")
                    self._output = self._socket.makefile("wb")
                elif not self._ticket and not self._process:
                    command = pinned_ssh_argv(self.target, forward_port=self.port)
                    self._diagnostics = TemporaryFile()
                    self._process = processes.spawn(
                        command,
                        scrub=True,
                        stdin=PIPE,
                        stdout=PIPE,
                        stderr=self._diagnostics,
                        text=False,
                        encoding=None,
                        errors=None,
                        own_tree=True,
                    )
                    self._input, self._output = self._process.stdout, self._process.stdin
                result = self._exchange(request, package)
            except BaseException:
                self._drop()
                raise
            timer = Timer(25, lambda: self._expire(timer))
            self._idle = timer
            timer.daemon = True
            timer.start()
            return result

    def _exchange(self, request, package):
        proc, channel = self._process, self._socket
        timeout = {"desktop": 10, "publish": 345, "restart": 75, "start": 75, "rollback": 75}.get(
            request["action"], 20
        )
        timed_out = Event()

        def interrupt():
            timed_out.set()
            self._interrupt(proc, channel)

        timer = Timer(timeout, interrupt)
        timer.daemon = True
        timer.start()
        try:
            if self._closed.is_set():
                raise ValueError("已解除连接。")
            return connect_stream(
                self.secret, request, package, self._input, self._output, identity=self.identity
            )
        except (OSError, ValueError) as exc:
            if timed_out.is_set():
                raise ValueError("连接或操作超时，接收端状态待核对。") from None
            if self._diagnostics and (reason := ssh_problem(self._diagnostics)):
                raise ValueError(reason) from None
            if self._ticket and isinstance(exc, OSError):
                raise ValueError("局域网连接已断开，请重新连接核对状态。") from None
            raise
        finally:
            timer.cancel()


class _Listener(ThreadingTCPServer):
    daemon_threads = True

    def verify_request(self, request, client_address):
        return not self.peer.revoked.is_set() and (
            not self.peer.lan or self.peer.lan.interface.contains(client_address[0])
        )

    def process_request(self, request, client_address):
        # Bound slow TLS handshakes before allocating threads.
        if not self.peer.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.peer.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            if self.peer.lan:
                request = self.peer.lan.context.wrap_socket(
                    request, server_side=True, do_handshake_on_connect=False
                )
            super().process_request_thread(request, client_address)
        finally:
            self.peer.slots.release()


class _Channel(StreamRequestHandler):
    def handle(self):
        peer = self.server.peer
        try:
            with peer.connections_lock:
                if peer.revoked.is_set():
                    return
                peer.connections.add(self.connection)
            self.connection.settimeout(8)
            if peer.lan:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.do_handshake()
                if not peer.lan.negotiate(peer, self.rfile, self.wfile):
                    return
            while not peer.revoked.is_set():
                nonce = secrets.token_hex(32)
                message = b"receiver:" + peer.identity.encode() + nonce.encode()
                _send(
                    self.wfile,
                    {"nonce": nonce, "identity": peer.identity, "proof": _proof(peer.secret, message)},
                )
                meta = _read(self.rfile)
                proof = meta.pop("proof", "")
                if not _valid_proof(peer.secret, b"sender:" + nonce.encode() + _record(meta), proof):
                    raise ValueError("接收端授权无效。")
                if peer.revoked.is_set():
                    return
                self._dispatch(peer, meta["request"], meta["bytes"])
                self.connection.settimeout(45)
        except ValueError as exc:
            with suppress(OSError):
                _send(self.wfile, {"rejected": str(exc)[:320]})
        except (KeyError, TypeError, OSError, RuntimeError, BadZipFile):
            with suppress(OSError):
                _send(self.wfile, {"rejected": "接收端无法处理此次操作，请核对授权、版本和应用入口。"})
        finally:
            with peer.connections_lock:
                peer.connections.discard(self.connection)

    def _dispatch(self, peer, request, size):
        if not isinstance(request, dict) or not isinstance(request.get("action"), str):
            raise ValueError("无效的运行操作。")
        action = request["action"]
        if action == "desktop":
            if type(size) is not int or size or not peer.desktop:
                raise ValueError("对方未启用桌面协助。")
            peer.authorize(request)
            _send(self.wfile, peer.desktop.handle(request))
            return
        fields = {"action", "projectId", "versionId", "expectedVersionId"}
        if action == "publish":
            fields |= {"release", "archiveSha256"}
        if (
            action not in OPERATIONS
            or set(request) - fields
            or type(size) is not int
            or not 0 <= size <= MAX_ARCHIVE
            or (size > 0) != (action == "publish")
        ):
            raise ValueError("操作或部署包大小无效。")
        peer.authorize(request)
        if not peer.host.entry and action not in ("probe", "status"):
            raise ValueError("接收端未开启应用部署和运行。")
        self.connection.settimeout(25)
        if size:
            with TemporaryDirectory(dir=peer.host.root) as td:
                package = Path(td) / "incoming.zip"
                _send(self.wfile, {"upload": True})
                deadline = monotonic() + 270
                with package.open("xb") as output:
                    while size:
                        part = self.rfile.read(min(size, 256 * 1024))
                        if not part or monotonic() > deadline or peer.revoked.is_set():
                            raise ValueError("应用上传超时或被中断。")
                        output.write(part)
                        size -= len(part)
                result = peer.host.perform(request, package)
        else:
            result = peer.host.perform(request)
        _send(self.wfile, {**result, "desktopAvailable": bool(peer.desktop)})


class Receiver:
    """The listener exists only while the receiving owner keeps the session enabled."""

    def __init__(self, root, entry, port=0, health="/", desktop=False, transport="ssh", interface=None):
        if type(desktop) is not bool or not entry and not desktop:
            raise ValueError("请开启应用接收或桌面协助。")
        if transport not in ("lan", "ssh") or (transport == "ssh" and interface is not None):
            raise ValueError("请选择有效的接收方式。")
        self.lan = LanInvitation(root, interface) if transport == "lan" else None
        self.desktop = DesktopConsent() if desktop else None
        root.mkdir(parents=True, exist_ok=True)
        self._lease = execution_lock(root)
        self._lease.__enter__()
        self.slots = BoundedSemaphore(4)
        self.connections = set()
        self.connections_lock = Lock()
        self.revoked = Event()
        self._owner_lock = Lock()
        self._contacted = False
        self.secret = secrets.token_urlsafe(32)
        self.since = time()
        try:
            self.host = ApplicationHost(root, entry, port, health)
            self.owner = (read_project_state(root / "release.json") or {}).get("owner")
            identifier = root / "identity.json"
            record = read_project_state(identifier)
            if record is None:
                record = {"id": uuid4().hex}
                write_project_state(identifier, record)
            self.identity = record["id"]
            address = self.lan.interface.address if self.lan else "127.0.0.1"
            self.server = _Listener((address, 0), _Channel)
            self.server.peer = self
            if self.lan:
                self.lan.start(self.server.server_address[1])
            Thread(target=self.server.serve_forever, args=(0.12,), daemon=True).start()
        except BaseException:
            if hasattr(self, "server"):
                self.server.server_close()
            if self.lan:
                self.lan.close()
            self._lease.__exit__(None, None, None)
            raise

    @property
    def code(self):
        if self.lan:
            return self.lan.code
        return f"FCR1.{self.server.server_address[1]}.{self.identity}.{self.secret}"

    def authorize(self, request):
        project = request.get("projectId")
        with self._owner_lock:
            if (
                self.revoked.is_set()
                or not isinstance(project, str)
                or not VERSION_ID.fullmatch(project)
                or self.owner
                and self.owner != project
            ):
                raise ValueError("接收端已关闭或该接收位置已绑定另一个项目。")
            self.owner = project
            self._contacted = True

    def state(self):
        return {
            "enabled": True,
            **(self.lan.public() if self.lan else {"transport": "ssh"}),
            "entry": self.host.entry,
            "port": self.host.port,
            "projectId": self.owner if self._contacted else None,
            "desktop": self.desktop.state() if self.desktop else None,
            "health": self.host.health,
            "since": self.since,
            **self.host.local_status(),
        }

    def close(self):
        if self.revoked.is_set():
            return
        self.revoked.set()
        if self.lan:
            self.lan.close()
        with self.connections_lock:
            for connection in self.connections:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
        self.server.shutdown()
        self.server.server_close()
        try:
            self.host.close()
        finally:
            self._lease.__exit__(None, None, None)
