"""Opt-in, IPv4 DNS-SD discovery scoped to an explicitly selected local interface."""

from __future__ import annotations

import os
import platform
import re
import secrets
import socket
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from threading import Event, Lock
from time import monotonic

_SERVICE = "_forchat._tcp.local."
_PRIVATE = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_LOOPBACK = "127.0.0.1"


@dataclass(frozen=True)
class Interface:
    name: str
    address: str
    network: IPv4Network

    def contains(self, address):
        try:
            ip = IPv4Address(address) if isinstance(address, str) else None
        except ValueError:
            return False
        if not ip or ip not in self.network:
            return False
        if self.address == _LOOPBACK:
            return address == _LOOPBACK
        return (
            any(ip in space for space in _PRIVATE)
            and ip != IPv4Address(self.address)
            and ip not in (self.network.network_address, self.network.broadcast_address)
        )

    def public(self):
        return {"name": self.name, "address": self.address, "prefix": self.network.prefixlen}


def interfaces():
    import ifaddr

    selected = os.environ.get("FORCHAT_LAN_INTERFACE", "")
    if selected == _LOOPBACK:
        return [Interface("仅限本机", _LOOPBACK, IPv4Network("127.0.0.1/32"))]
    networks = {}
    for adapter in ifaddr.get_adapters():
        for item in adapter.ips:
            if not item.is_IPv4 or selected and item.ip != selected:
                continue
            ip = IPv4Address(item.ip)
            if not any(ip in space for space in _PRIVATE) or not 1 <= item.network_prefix <= 30:
                continue
            network = IPv4Network((ip, item.network_prefix), strict=False)
            if not any(network.subnet_of(space) for space in _PRIVATE):
                continue
            networks[item.ip] = Interface(adapter.nice_name or item.ip, item.ip, network)
    return sorted(
        networks.values(),
        key=lambda n: (
            bool(re.search("vpn|virtual|tunnel|hyper-v|docker|wsl|vmware|bluetooth", n.name, re.I)),
            n.network.prefixlen == 30,
            n.name,
            n.address,
        ),
    )


def select_interface(address):
    for item in interfaces():
        if item.address == address:
            return item
    raise ValueError("请先选择本机处于同一局域网的网卡。")


def route(host, port, interface=None):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("请填写接收端显示的连接端口。")
    for item in interfaces():
        if (interface is None or item.address == interface) and item.contains(host):
            return item
    raise ValueError("目标地址必须在本机所选网卡的局域网内。")


def _mdns(interface):
    from zeroconf import IPVersion, Zeroconf

    return Zeroconf(interfaces=[interface.address], ip_version=IPVersion.V4Only)


def announce(interface, port):
    from zeroconf import ServiceInfo

    instance = "ForChat-" + secrets.token_hex(5)
    name = (platform.node() or "ForChat")[:48]
    info = ServiceInfo(
        _SERVICE,
        instance + "." + _SERVICE,
        addresses=[socket.inet_aton(interface.address)],
        port=port,
        properties={b"v": b"1", b"name": name.encode("utf-8")},
        server=instance + ".local.",
    )
    mdns = _mdns(interface)
    try:
        mdns.register_service(info, ttl=15)
        return mdns
    except BaseException:
        mdns.close()
        raise


def _record(info, interface):
    if not info or info.type != _SERVICE or info.properties.get(b"v") != b"1":
        return None
    if type(info.port) is not int or not 1024 <= info.port <= 65535:
        return None
    address = next((host for host in info.parsed_addresses() if interface.contains(host)), None)
    if not address:
        return None
    text = (info.properties.get(b"name") or b"").decode("utf-8", errors="replace")
    name = "".join(c for c in text if c.isprintable())[:48].strip()
    return {"name": name or "ForChat", "host": address, "port": info.port}


def discover(address):
    """A short DNS-SD browse. No host scan, no TCP connection, no secrets in discovery."""
    from zeroconf import ServiceBrowser

    interface = select_interface(address)
    ready = Event()
    guard = Lock()
    found = {}

    class Listener:
        def add_service(self, mdns, kind, name):
            if kind != _SERVICE or len(name) > 180:
                return
            with guard:
                if len(found) < 32:
                    found[name] = None
                    ready.set()

        update_service = add_service

        def remove_service(self, mdns, kind, name):
            with guard:
                found.pop(name, None)

    mdns = _mdns(interface)
    try:
        browser = ServiceBrowser(mdns, _SERVICE, Listener())
        try:
            deadline = monotonic() + 1.6
            results = {}
            while monotonic() < deadline:
                with guard:
                    pending = [k for k, v in found.items() if v is None]
                    ready.clear()
                if not pending:
                    if not ready.wait(min(0.25 if results else 1.6, max(0, deadline - monotonic()))):
                        break
                    continue
                for name in pending:
                    timeout = min(350, int((deadline - monotonic()) * 1000))
                    if timeout <= 0:
                        break
                    item = _record(mdns.get_service_info(_SERVICE, name, timeout=timeout), interface)
                    with guard:
                        if name in found:
                            found[name] = True
                            if item:
                                results[(item["host"], item["port"])] = item
            return list(results.values())
        finally:
            browser.cancel()
    finally:
        mdns.close()
