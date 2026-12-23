"""Direct LAN pairing. TLS protects the stream. SPAKE2 binds the short PIN to that receiver's certificate."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import socket
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic, time

from forchat import lan_network

from .remote_wire import _proof, _read, _response, _send, _valid_proof

_PAIR_SECONDS = 300
_MAX_GUESSES = 5
_INVALID = "配对未通过。请核对接收端地址和本次八位配对码。"
_EXPIRED = "配对码已失效，请在接收端生成新码。"


def _server_context(root):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "ForChat LAN")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0
    # SSLContext needs a filename. Only encrypted key material ever reaches the temporary file.
    password = secrets.token_hex(32).encode()
    with TemporaryDirectory(dir=root) as tmp:
        chain = Path(tmp) / "ephemeral.pem"
        chain.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(password),
            )
            + certificate.public_bytes(serialization.Encoding.PEM)
        )
        context.load_cert_chain(str(chain), password=password)
    return context, certificate.fingerprint(hashes.SHA256())


def _open(target, fingerprint=None):
    interface = lan_network.route(target["host"], target["port"], target.get("interface"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    # There is no public CA for these devices. Verify the DER fingerprint below, authenticated
    # on first pairing through SPAKE2. Never send a project operation before that check.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection(
            (target["host"], target["port"]), timeout=6, source_address=(interface.address, 0)
        ) as raw:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            channel = context.wrap_socket(raw)
    except ssl.SSLError:
        raise ValueError("目标未能建立 ForChat 局域网加密连接，请核对连接端口。") from None
    except OSError:
        raise ValueError(
            "局域网连接失败，请核对地址、网卡和接收状态。访客网络或防火墙可能阻止连接。"
        ) from None
    actual = hashlib.sha256(channel.getpeercert(binary_form=True)).digest()
    if fingerprint is not None and not hmac.compare_digest(fingerprint, actual):
        channel.close()
        raise ValueError("接收端证书已更换，请核对设备后重新配对。")
    return channel, actual


@dataclass(frozen=True)
class LanTicket:
    identity: str
    fingerprint: bytes = field(repr=False)
    secret: str = field(repr=False)

    def connect(self, target):
        channel, _ = _open(target, self.fingerprint)
        try:
            channel.sendall(b'{"mode":"session"}\n')
            channel.settimeout(None)
            return channel
        except BaseException:
            channel.close()
            raise


def _keys(exchange, payload):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from spake2.spake2 import SPAKEError

    if not isinstance(payload, str) or not re.fullmatch("[0-9a-f]{66}", payload):
        raise ValueError(_INVALID)
    try:
        shared = exchange.finish(bytes.fromhex(payload))
    except (SPAKEError, ArithmeticError, ValueError, AssertionError, TypeError):
        raise ValueError(_INVALID) from None
    derived = HKDF(
        algorithm=hashes.SHA256(), length=96, salt=None, info=b"ForChat LAN v1 confirmation and session"
    ).derive(shared)
    return derived[:32].hex(), derived[32:64].hex(), derived[64:].hex()


def _exchange(pin, fingerprint, *, receiver=False):
    from spake2 import SPAKE2_A, SPAKE2_B

    role = SPAKE2_B if receiver else SPAKE2_A
    return role(pin.encode("ascii"), idA=b"ForChat LAN v1", idB=fingerprint)


def pair(target, code, project, expected_identity=None):
    if not isinstance(code, str) or not re.fullmatch("[0-9]{8}", code):
        raise ValueError("请输入接收端显示的八位数字配对码。")
    channel, fingerprint = _open(target)
    with channel, channel.makefile("rb") as incoming, channel.makefile("wb") as outgoing:
        exchange = _exchange(code, fingerprint)
        _send(outgoing, {"mode": "pair", "message": exchange.start().hex()})
        peer = _response(incoming)
        identity = peer.get("identity")
        if not isinstance(identity, str) or not re.fullmatch("[a-f0-9]{32}", identity):
            raise ValueError(_INVALID)
        server, client, key = _keys(exchange, peer.get("message"))
        if not _valid_proof(server, identity.encode(), peer.get("proof")):
            raise ValueError(_INVALID)
        if expected_identity and identity != expected_identity:
            raise ValueError("该项目已有上线版本，更换设备前请先解除关联。")
        _send(outgoing, {"projectId": project, "proof": _proof(client, project.encode())})
        if _response(incoming) != {"paired": True}:
            raise ValueError(_INVALID)
        return LanTicket(identity, fingerprint, key)


class LanInvitation:
    def __init__(self, root, address):
        self.interface = lan_network.select_interface(address)
        root.mkdir(parents=True, exist_ok=True)
        self.context, self.fingerprint = _server_context(root)
        self.lock = Lock()
        self._publisher = None
        self._closed = False
        self._paired = False
        self._discovery = "starting"
        self.port = None
        self.renew()

    def renew(self):
        with self.lock:
            if self._paired or self._closed:
                raise ValueError("接收端已配对或关闭。")
            self._pin = f"{secrets.randbelow(100_000_000):08d}"
            self._deadline = monotonic() + _PAIR_SECONDS
            self._expires = time() + _PAIR_SECONDS
            self._remaining = _MAX_GUESSES
            self._generation = object()
            return self._pin

    @property
    def code(self):
        return self._pin

    def public(self):
        with self.lock:
            validity = (
                "paired"
                if self._paired
                else "expired"
                if self._remaining <= 0 or monotonic() >= self._deadline
                else "waiting"
            )
            return {
                "transport": "lan",
                "interface": self.interface.address,
                "listenPort": self.port,
                "pairing": validity,
                "expiresAt": None if self._paired else self._expires,
                "discovery": self._discovery,
            }

    def start(self, port):
        self.port = port
        Thread(target=self._announce, daemon=True).start()

    def _announce(self):
        try:
            publisher = lan_network.announce(self.interface, self.port)
        except Exception:
            # Some networks disable multicast. Direct addressing still works.
            with self.lock:
                if not self._closed and not self._paired:
                    self._discovery = "manual"
            return
        with self.lock:
            if not self._closed and not self._paired:
                self._publisher = publisher
                self._discovery = "visible"
                return
        publisher.close()

    def _unpublish(self):
        publisher, self._publisher = self._publisher, None
        self._discovery = "off"
        if publisher:
            Thread(target=publisher.close, daemon=True).start()

    def close(self):
        with self.lock:
            self._closed = True
            self._pin = ""
            self._unpublish()

    def negotiate(self, peer, incoming, outgoing):
        request = _read(incoming)
        with self.lock:
            if request == {"mode": "session"}:
                if self._closed or not self._paired:
                    raise ValueError("请先完成局域网配对。")
                return True
            if request.get("mode") != "pair" or set(request) != {"mode", "message"}:
                raise ValueError("无效的局域网请求。")
            if self._closed or self._paired or monotonic() >= self._deadline or self._remaining <= 0:
                raise ValueError(_EXPIRED)
            self._remaining -= 1
            generation = self._generation
            exchange = _exchange(self._pin, self.fingerprint, receiver=True)

        hello = exchange.start()
        server, client, key = _keys(exchange, request["message"])
        _send(
            outgoing,
            {
                "message": hello.hex(),
                "identity": peer.identity,
                "proof": _proof(server, peer.identity.encode()),
            },
        )
        finish = _read(incoming)
        project = finish.get("projectId")
        if not isinstance(project, str) or not _valid_proof(client, project.encode(), finish.get("proof")):
            raise ValueError(_INVALID)
        with self.lock:
            if (
                self._closed
                or self._paired
                or generation is not self._generation
                or monotonic() >= self._deadline
            ):
                raise ValueError(_EXPIRED)
            peer.authorize(finish)
            peer.secret = key
            self._pin = ""
            self._paired = True
            self._unpublish()
        _send(outgoing, {"paired": True})
        return False
