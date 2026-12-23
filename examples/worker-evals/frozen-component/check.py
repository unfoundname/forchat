"""Verify a frozen static component contract, including its HTML structure."""
import sys
from html.parser import HTMLParser
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))


class Fragment(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "root", "attrs": {}, "children": [], "text": ""}
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs) -> None:
        assert tag in {"article", "h2", "p", "a"}, f"unexpected element: {tag}"
        assert len(dict(attrs)) == len(attrs), "duplicate HTML attribute"
        node = {"tag": tag, "attrs": dict(attrs), "children": [], "text": ""}
        self.stack[-1]["children"].append(node)
        self.stack.append(node)

    def handle_endtag(self, tag) -> None:
        assert len(self.stack) > 1 and self.stack[-1]["tag"] == tag, "unbalanced HTML"
        self.stack.pop()

    def handle_data(self, data) -> None:
        self.stack[-1]["text"] += data


def check() -> None:
    from check_support import css_rules, preserve_seed, read_json, read_text

    preserve_seed(CASE, {"component.html", "component.css"})
    spec = read_json("spec.json")
    fragment = Fragment()
    fragment.feed(read_text("component.html"))
    fragment.close()
    assert len(fragment.stack) == 1, "unclosed HTML element"
    assert not fragment.root["text"].strip(), "text outside the component"
    assert len(fragment.root["children"]) == 1, "expected one root component"
    card = fragment.root["children"][0]
    assert card["tag"] == "article" and card["attrs"] == {
        "class": "release-card", "data-component": "release-card"
    }, "root must be article.release-card with its data-component"
    assert not card["text"].strip(), "use the three specified child elements"
    children = card["children"]
    assert [node["tag"] for node in children] == ["h2", "p", "a"], "child order must be h2, p, a"
    expected = [
        ({"class": "release-card__title"}, spec["title"]),
        ({"class": "release-card__summary"}, spec["summary"]),
        ({"class": "release-card__action", "href": spec["action"]["href"]}, spec["action"]["label"]),
    ]
    for node, (attrs, text) in zip(children, expected):
        assert node["attrs"] == attrs and not node["children"], "unexpected child attributes or markup"
        assert node["text"].strip() == text, "component text differs from spec.json"
    assert css_rules(read_text("component.css")) == spec["css"], "CSS declarations differ from frozen spec"


if __name__ == "__main__":
    from check_support import run_check

    run_check(check)
