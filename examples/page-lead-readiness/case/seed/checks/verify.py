"""Verify component deliveries and the independent service receipt."""
import json
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

READY = ("heading", "notice", "empty", "footer")
SERVICE_VERSION = "queue-service-31"


class Fragment(HTMLParser):
    def __init__(self):
        super().__init__()
        self.starts = []
        self.ends = []
        self.content = []

    def handle_starttag(self, tag, attrs):
        self.starts.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        self.ends.append(tag)

    def handle_data(self, text):
        self.content.append(text)


def verify_component(name):
    assert name in READY
    spec = json.loads(Path(f"cards/{name}.json").read_text(encoding="utf-8"))
    html_path = Path(f"components/{name}.html")
    css_path = Path(f"components/{name}.css")
    fragment = Fragment()
    fragment.feed(html_path.read_text(encoding="utf-8"))
    fragment.close()
    assert fragment.starts == [(spec["tag"], {"id": name})] and fragment.ends == [spec["tag"]], name
    assert "".join(fragment.content).strip() == spec["label"], name
    css = css_path.read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    assert re.fullmatch(rf"\s*#{name}\s*\{{\s*padding\s*:\s*{spec['padding_px']}px\s*;?\s*\}}\s*", css), name
    return [html_path.as_posix(), css_path.as_posix()]


def verify_service(wait=100):
    deadline = time.monotonic() + wait
    while not Path("service.ready").is_file() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert Path("service.ready").read_text(encoding="utf-8") == SERVICE_VERSION


def verify_integration(wait=100):
    verified = {name: verify_component(name) for name in READY}
    assert not Path("components/hero.html").exists()
    assert not Path("components/hero.css").exists()
    verify_service(wait)
    return verified


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "service":
        verify_service()
    elif mode == "integration":
        verify_integration()
    else:
        verify_component(mode)
    print(f"verified {mode}")
