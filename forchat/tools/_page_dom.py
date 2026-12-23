"""Recover a blank browser DOM dump using the existing main-document verifier."""
from . import _candidate_browser


def document_from_dump(url: str, stdout: str | None) -> str:
    if stdout and stdout.strip():
        return stdout

    missing = "浏览器没有返回 DOM"
    try:
        with _candidate_browser.candidate_evidence():
            html = _candidate_browser.document(url)
    except Exception as exc:
        detail = str(exc).partition("\n")[0][:300] or type(exc).__name__
        raise ValueError(f"{missing}。重新读取主文档失败（{detail}）") from exc
    if not html.strip():
        raise ValueError(missing)
    return html
