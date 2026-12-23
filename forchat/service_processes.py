"""Inspect sockets only for supervised process groups and embedded project previews."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from socket import SOCK_DGRAM
from subprocess import Popen
from urllib.parse import urlsplit

import psutil

from . import exec as processes


@dataclass(frozen=True)
class Source:
    project: str
    kind: str
    name: str
    process: Popen | None
    channel: str | None = None
    run: str | None = None
    preview: object | None = None
    url: str | None = None
    space: str | None = None


@dataclass
class Listener:
    source: Source
    members: list[dict]
    leader: dict | None = None

    @property
    def key(self):
        # A restart creates a new owner even when the command and port are reused.
        src = self.source
        member = self.leader["key"] if self.leader else None
        return src.project, src.kind, src.process or src.preview, member

    @property
    def stops_shell(self):
        src = self.source
        return bool(self.leader and src.process is not None
                    and self.leader["pid"] == processes.terminal_pid(src.process))

    def describe(self):
        src = self.source
        return {
            "source": src.kind, "owner": src.name, "channel": src.channel, "run": src.run,
            "space": src.space,
            "members": self.members, "url": src.url, "endsTerminal": self.stops_shell,
        }


def _endpoints(ids):
    sockets = defaultdict(set)
    if ids:
        # Read local OS tables once per cycle. No connections, DNS or HTTP probes.
        for link in psutil.net_connections(kind="inet"):
            if link.pid not in ids or not link.laddr or not link.laddr.port:
                continue
            if link.status == psutil.CONN_LISTEN:
                proto = "TCP"
            elif link.type == SOCK_DGRAM and not link.raddr:
                proto = "UDP"
            else:
                continue
            sockets[link.pid].add((proto, link.laddr.ip, link.laddr.port))
    return sockets


def owned_loopback_ports(process, address):
    """Only TCP listeners belonging to this live managed tree, never just a printed URL."""
    try:
        sockets = _endpoints(processes.owned_process_ids(process))
        live = processes.owned_process_ids(process)
    except (psutil.Error, OSError):
        return set()
    return {port for pid, entries in sockets.items() if pid in live
            for proto, host, port in entries if proto == "TCP" and host == address}


def _inspect(source, pids, sockets):
    process = source.process
    children = []
    for pid in sorted(pids):
        ports = sockets.get(pid)
        if not ports and (pid in (process.pid, processes.terminal_pid(process)) or not source.channel):
            continue
        try:
            item = psutil.Process(pid)
            name = item.name()
            if not ports and name.lower() in {"conhost.exe", "openconsole.exe"}:
                continue
            children.append({
                "pid": pid, "key": processes.child_identity(item), "name": name,
                "parent": item.ppid(),
                "ports": [{"protocol": protocol, "host": host, "port": port}
                          for protocol, host, port in sorted(ports or ())],
            })
        except psutil.NoSuchProcess:
            continue
    if not children:
        return []
    # A PID may already have been recycled between the two system calls.
    live = processes.owned_process_ids(process)
    return [child for child in children if child["pid"] in live]


def inspect_services(sources):
    """Return the current service groups and the same process details for terminal views."""
    trees = [(src, processes.owned_process_ids(src.process)) for src in sources if src.process]
    sockets = _endpoints({pid for _, tree in trees for pid in tree})
    listeners = []
    details = {}
    for src, pids in trees:
        members = _inspect(src, pids, sockets)
        if src.channel:
            details[src.channel] = (processes.terminal_pid(src.process), members)
        listening = [m for m in members if m["ports"]]
        if src.kind == "terminal":
            by_id = {m["pid"]: m for m in members}
            parents = {m["pid"]: m["parent"] for m in members if m["pid"] != processes.terminal_pid(src.process)}
            branches = defaultdict(list)
            for member in listening:
                branches[processes.child_branch(member["pid"], parents)].append(member)
            for pid, group in branches.items():
                listeners.append(Listener(src, group, by_id[pid]))
        elif listening:
            listeners.append(Listener(src, listening))
    for src in sources:
        if src.preview and not src.process and src.url:
            endpoint = urlsplit(src.url)
            listeners.append(Listener(src, [{
                "pid": None, "name": "静态预览", "key": "static",
                "ports": [{"protocol": "TCP", "host": endpoint.hostname, "port": endpoint.port}],
            }]))
    return listeners, details
