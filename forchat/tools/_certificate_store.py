"""Catch common host certificate-store mutations before a Windows worker command starts."""
from __future__ import annotations

import re

_CMD = r"(?:^|[=;|&{(\n])\s*['\"]?(?:[\w.]+\\)?"
_CERT_CMDLET = re.compile(_CMD + r"(?:New-SelfSignedCertificate|Import-(?:Pfx)?Certificate)\b", re.I)
_CERT_UTILITY = re.compile(r"\b(?:certutil|certmgr)(?:\.exe)?\b[^;|\n]*?(?:\s|['\"])[-/]"
                           r"(?:addstore|delstore|importpfx|add|del)(?=\s|['\"]|$)", re.I)
_STORE_WRITE = re.compile(r"\.\s*(?:Add(?:Range)?|Remove(?:Range)?)\s*\(", re.I)
_PROVIDER_WRITE = re.compile(
    _CMD + r"(?:Copy-Item|Move-Item|Remove-Item|Set-Item(?:Property)?|New-Item(?:Property)?|"
    r"Remove-ItemProperty|cp|copy|mv|move|rm|del|reg(?:\.exe)?\s+(?:add|delete|copy))\b"
    r"[^;|\n]*(?:\bCert:[\\/]|[\\/]SystemCertificates[\\/])", re.I,
)


def certificate_store_problem(command: list[str] | str) -> str | None:
    text = command if isinstance(command, str) else " ".join(command)
    if (_CERT_CMDLET.search(text) or _CERT_UTILITY.search(text) or _PROVIDER_WRITE.search(text)
            or ("x509store" in text.lower() and _STORE_WRITE.search(text))):
        return ("错误：工作流禁止在宿主创建测试签名证书或修改 Windows 证书库。"
                "请在独立、可销毁的 Windows 虚拟机或已预配的签名环境验证；"
                "当前仅记录受阻步骤并继续其他可执行工作。")
    return None
