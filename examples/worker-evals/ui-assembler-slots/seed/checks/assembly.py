"""Check slot order on the local page."""
from html.parser import HTMLParser
from pathlib import Path


class Parser(HTMLParser):
    slots = []

    def handle_starttag(self, tag, attrs):
        if slot := dict(attrs).get("data-slot"):
            self.slots.append(slot)


page = Path("page.html").read_text(encoding="utf-8")
parser = Parser()
parser.feed(page)
assert parser.slots == ["banner", "summary"]
assert "<!-- banner -->" not in page and "<!-- summary -->" not in page
print("both slots mounted in order")
