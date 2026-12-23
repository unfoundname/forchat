"""Independent shell and catalog checks shared by the reference cases."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

from playwright.sync_api import sync_playwright


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


def check_shell(root, *, team=False):
    html = (root / "index.html").read_text(encoding="utf-8")
    document = Shell()
    document.feed(html)
    ids = {node.get("id"): tag for tag, node in document.nodes if node.get("id")}
    assert ids["search-form"] == "form" and ids["search-input"] == "input", "缺少结构化搜索表单"
    assert ids["video-dialog"] == "dialog" and "feed-list" in ids and "categories" in ids, "缺少页面区块"
    assert any(tag == "html" and node.get("lang") == "zh-CN" for tag, node in document.nodes), "页面语言"
    assert sum(tag == "h1" for tag, _ in document.nodes) == 1, "需要唯一一级标题"
    assert ("外景片单" if team else "镜头索引") in html, "标题和案例不匹配"
    assert any(tag == "link" and node.get("href") == "theme.css" for tag, node in document.nodes), "样式未挂载"
    scripts = [node for tag, node in document.nodes if tag == "script"]
    assert [node.get("src") for node in scripts] == ["catalog.js", "app.js"], "脚本顺序不匹配"
    assert all("defer" in node for node in scripts), "脚本必须使用 defer"


def check_catalog(browser, root):
    page = browser.new_page()
    try:
        page.add_script_tag(path=root / "catalog.js")
        result = page.evaluate("""() => {
            const items = [
              {id:'a',title:'Forest',creator:'Dai',category:'outdoors',views:5,featured:true},
              {id:'b',title:'Moon',creator:'Bai',category:'science',views:40,featured:false},
              {id:'c',title:'Oceans',creator:'Dai',category:'outdoors',views:20,featured:true}
            ];
            const c = window.createCatalog(items);
            const ids = rows => rows.map(row => row.id);
            const search = c.query({q:' DAI ',category:'outdoors',page:2,size:1});
            return [ids(c.query().items), ids(search.items), search.total, search.pages,
                    c.query({q:'n/a'}).pages, c.get('b').title, c.get('z'), ids(c.featured()),
                    ids(c.top(2)), ids(items)];
        }""")
        assert result == [["a", "b", "c"], ["c"], 2, 2, 0, "Moon", None, ["a", "c"], ["b", "c"],
                          ["a", "b", "c"]], "查询、分页、精选或排序与合约不一致"
    finally:
        page.close()


def check_seed(root, seed):
    for source in seed.rglob("*"):
        if source.is_file() and "__pycache__" not in source.parts:
            target = root / source.relative_to(seed)
            assert target.is_file() and target.read_bytes() == source.read_bytes(), f"冻结输入被改写: {target.name}"


def main(mode, seed):
    root = Path.cwd()
    check_seed(root, seed)
    if mode == "shell":
        check_shell(root)
    elif mode == "catalog":
        with sync_playwright() as api:
            browser = api.chromium.launch()
            try:
                check_catalog(browser, root)
            finally:
                browser.close()
    else:
        raise ValueError(f"unknown standalone check: {mode}")
    print("PASS", mode)
