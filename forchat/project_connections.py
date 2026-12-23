"""Owner-scoped connection settings, receiver sessions and attended desktop control."""

from __future__ import annotations

from threading import RLock

from . import lan_network
from .project_deploy_transport import LOCAL_KEYS, target_settings, transfer
from .remote_desktop import DesktopClient
from .remote_lan import LanTicket, pair
from .remote_link import Receiver, Tunnel, parse_pairing


class DeploymentConflict(ValueError):
    pass


def _destination(target):
    if target.get("transport") == "lan":
        return {"transport": "lan", "receiverId": target["receiverId"]}
    return {key: value for key, value in target.items() if key not in LOCAL_KEYS | {"archivePath"}}


class ProjectConnections:
    def __init__(self, tasks, ship=None):
        self.tasks = tasks
        self.root = tasks.sessions.root / "project-deployment"
        self.ship = ship
        self._lock = RLock()
        self._receivers = {}
        self._links = {}
        self._closed = False

    def networks(self, project_id):
        self._record(project_id)
        return {"interfaces": [item.public() for item in lan_network.interfaces()]}

    def discover(self, project_id, address):
        self._record(project_id)
        try:
            return {"devices": lan_network.discover(address)}
        except ValueError:
            raise
        except Exception:
            return {"devices": [], "warning": "此网络无法自动发现。请直接输入接收端显示的地址。"}

    def receive(self, project_id, entry, port=0, health="/", desktop=False, transport="ssh", interface=None):
        with self._lock:
            directory = self._record(project_id).parent / "received"
            if self._closed or project_id in self._receivers:
                raise DeploymentConflict("当前不能重复开启接收。")
            peer = Receiver(directory, entry, port, health, desktop, transport, interface)
            self._receivers[project_id] = peer
            return {"receiver": peer.state(), "code": peer.code}

    def renew(self, project_id):
        with self._lock:
            self._record(project_id)
            peer = self._receivers.get(project_id)
            if not peer or not peer.lan:
                raise DeploymentConflict("请先开启局域网接收。")
            code = peer.lan.renew()
            return {"receiver": peer.state(), "code": code}

    def activity(self, project_id):
        """Small sidebar signal. Never expose the invite, address, keys or logs via workspace."""
        with self._lock:
            peer = self._receivers.get(project_id)
            if peer:
                status = peer.desktop.state()["status"] if peer.desktop else None
                if status == "pending":
                    return "incoming"
                return "sharing" if status in ("approved", "window") else "receiving"
            client = self._links.get(project_id, {}).get("desktop")
            if client and client.state()["status"] in ("pending", "approved", "window"):
                return "assisting"
        return None

    def revoke(self, project_id, *, archive=False):
        with self._lock:
            if archive:
                self._disconnect(project_id)
            else:
                self._record(project_id)
            peer = self._receivers.pop(project_id, None)
        if peer:
            peer.close()
        return {"enabled": False}

    def close(self):
        with self._lock:
            self._closed = True
            peers = list(self._receivers.values())
            self._receivers.clear()
            for project in list(self._links):
                self._disconnect(project)
        for peer in peers:
            peer.close()

    def _link(self, project_id, target):
        with self._lock:
            link = self._links.get(project_id)
            return link if link and link["target"] == target else None

    def _disconnect(self, project_id):
        link = self._links.pop(project_id, None)
        if link:
            if link.get("desktop"):
                link["desktop"].close()
            for connection in link["channels"].values():
                connection.close()

    def _channel(self, link, kind):
        # Application uploads must not delay a desktop revocation.
        if self.ship:
            destination = {**link["target"], "receiverCode": link["code"]}
            return lambda req, package=None: self.ship(destination, req, package)
        channels = link["channels"]
        if kind not in channels:
            channels[kind] = Tunnel(link["target"], link["code"])
        return channels[kind].send

    def decide(self, project_id, invitation, decision):
        self._record(project_id)
        with self._lock:
            peer = self._receivers.get(project_id)
            if not peer or not peer.desktop:
                raise DeploymentConflict("本机未开启桌面协助。")
            return peer.desktop.decide(invitation, decision)

    def desktop(self, project_id, operation, *, mode=None, invitation=None):
        target = self._read(self._record(project_id))["target"]
        with self._lock:
            link = self._link(project_id, target)
            if not link:
                raise DeploymentConflict("请先配对接收端。")
            client = link.get("desktop")
            if operation == "request":
                if not (link.get("connection") or {}).get("desktopAvailable"):
                    raise DeploymentConflict("请先连接已开启桌面协助的接收端。")
                if client and client.state()["status"] in ("idle", "pending", "approved", "window"):
                    raise DeploymentConflict("已有桌面请求。")
                client = DesktopClient(target["host"], project_id, self._channel(link, "desktop"))
                link["desktop"] = client
            elif not client or client.state()["invitation"] != invitation:
                raise DeploymentConflict("桌面邀请已失效。")
        if operation == "request":
            try:
                client.request(mode)
            except (ValueError, OSError, RuntimeError):
                client.close()
                raise
        elif operation == "open":
            client.open()
        elif operation == "end":
            client.close()
        else:
            raise ValueError("未知桌面操作。")
        return client.state()

    def _send(self, target, args, package=None):
        if target.get("kind") == "application":
            with self._lock:
                link = self._link(args["projectId"], target)
                if not link:
                    raise DeploymentConflict("请向对方获取本次授权码并重新配对。")
                send = self._channel(link, "app")
            return send(args, package)
        return (self.ship or transfer)(target, args, package)

    def configure(self, project_id: str, raw: dict) -> dict:
        path = self._record(project_id)
        settings = dict(raw)
        with self._reserve(path):
            state = self._recover(path)
            previous = state["target"]
            code = None
            if settings.get("kind") == "application" and settings.get("transport") == "lan":
                pin = settings.pop("receiverCode", "")
                target = target_settings(settings)
                if state["current"] and previous.get("transport") != "lan":
                    raise DeploymentConflict("此项目已有上线版本，更换目标前请先解除关联。")
                if pin == "":
                    link = self._link(project_id, previous)
                    if (
                        not link
                        or not isinstance(link["code"], LanTicket)
                        or any(target[key] != previous.get(key) for key in ("host", "port", "interface"))
                    ):
                        raise ValueError("请填写本次局域网配对码。")
                    code = link["code"]
                else:
                    expected = previous["receiverId"] if state["current"] else None
                    code = pair(target, pin, project_id, expected)
                target["receiverId"] = code.identity
            elif settings.get("kind") == "application":
                if "receiverId" in settings:
                    raise ValueError("接收端编号由授权码确定。")
                code = settings.pop("receiverCode", "")
                if code == "":
                    link = self._link(project_id, previous)
                    code = link["code"] if link else ""
                _, settings["receiverId"], _ = parse_pairing(code)
                target = target_settings(settings)
            else:
                target = target_settings(settings)
            if state["current"] and _destination(previous) != _destination(target):
                raise DeploymentConflict("此项目已有上线版本。更换目标前请先解除关联。")
            if previous != target:
                state.pop("connection", None)
            state["target"] = target
            self._write(path, state)
            with self._lock:
                self._record(project_id)
                if self._closed:
                    raise DeploymentConflict("本机服务已关闭。")
                self._disconnect(project_id)
                if code:
                    self._links[project_id] = {"target": target, "code": code, "channels": {}}
            return self._view(project_id, state)

    def detach(self, project_id, host):
        path = self._record(project_id)
        with self._reserve(path):
            state = self._recover(path)
            if not state["target"] or host != state["target"]["host"]:
                raise DeploymentConflict("远程目标已变化。")
            with self._lock:
                self._disconnect(project_id)
            state.pop("connection", None)
            state.update(target=None, current=None, previous=None)
            self._write(path, state)
            return self._view(project_id, state)
