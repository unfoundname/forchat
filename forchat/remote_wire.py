"""Authenticated project requests and receipts shared by SSH and LAN transports."""

import hmac
import json
import re
import shutil

_MAX_RECORD = 128 * 1024


class RemoteRejected(ValueError):
    """A peer answered the request, but would not perform the requested action."""


def _record(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode(
        "ascii"
    )


def _send(stream, data):
    payload = _record(data)
    if len(payload) > _MAX_RECORD:
        raise ValueError("应用管理回执过长。")
    stream.write(payload + b"\n")
    stream.flush()


def _read(stream):
    line = stream.readline(_MAX_RECORD + 1)
    if not line.endswith(b"\n"):
        raise ValueError("接收端连接中断，请核对网络及接收端是否仍在运行。")
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        raise ValueError("无法识别接收端的回执。") from None
    if not isinstance(data, dict):
        raise ValueError("无效的应用管理回执。")
    return data


def _proof(key, message):
    return hmac.digest(key.encode("ascii"), message, "sha256").hex()


def _valid_proof(key, message, proof):
    return isinstance(proof, str) and proof.isascii() and hmac.compare_digest(_proof(key, message), proof)


def _response(stream):
    reply = _read(stream)
    if "rejected" in reply:
        raise RemoteRejected(str(reply["rejected"])[:320])
    return reply


def connect_stream(secret, request, package, incoming, outgoing, *, identity):
    """Authenticate before sending project metadata or bytes. Never send the pairing code."""
    peer = _read(incoming)
    challenge = peer.get("nonce")
    if (
        peer.get("identity") != identity
        or not isinstance(challenge, str)
        or not re.fullmatch("[a-f0-9]{64}", challenge)
        or not _valid_proof(secret, b"receiver:" + identity.encode() + challenge.encode(), peer.get("proof"))
    ):
        raise ValueError("接收端授权已失效，请重新配对。")
    data = {"request": request, "bytes": package.stat().st_size if package is not None else 0}
    proof = _proof(secret, b"sender:" + challenge.encode() + _record(data))
    _send(outgoing, {**data, "proof": proof})
    if package is not None:
        if _response(incoming) != {"upload": True}:
            raise ValueError("接收端未确认上传。")
        with package.open("rb") as source:
            shutil.copyfileobj(source, outgoing, 256 * 1024)
        outgoing.flush()
    return _response(incoming)
