"""Run independent Conduit API, persistence, and browser acceptance checks."""
from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from playwright.sync_api import expect, sync_playwright

from forchat.exec import kill_tree, release, spawn

HTTP = build_opener(ProxyHandler({}))
PASSWORD = "Conduit-smoke-2026!"
TOPIC = "acceptance-only-topic"


def port_number():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def running_app(root, db):
    port = port_number()
    base = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-B", "server.py", "--host", "127.0.0.1", "--port", str(port), "--db", str(db)]
    with tempfile.TemporaryFile(mode="w+b") as logs:
        process = spawn(
            command, cwd=root, scrub=True, stdout=logs, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = time.monotonic() + 12
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with HTTP.open(base + "/", timeout=1) as response:
                        if response.status == 200:
                            break
                except (OSError, URLError):
                    time.sleep(0.1)
            else:
                if process.poll() is None:
                    kill_tree(process)
                process.wait(timeout=5)
                logs.seek(0)
                output = logs.read().decode("utf-8", errors="replace")[-3000:]
                raise AssertionError(f"Conduit server did not become ready. Exit: {process.returncode}\n{output}")
            yield base
        finally:
            if process.poll() is None:
                kill_tree(process)
            process.wait(timeout=5)
            release(process)


class ConduitAPI:
    def __init__(self, base):
        self.base = base

    def call(self, method, path, *, body=None, token=None, statuses=(200,)):
        headers = {"Accept": "application/json"}
        raw = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            raw = json.dumps(body).encode("utf-8")
        if token is not None:
            headers["Authorization"] = f"Token {token}"
        request = Request(self.base + "/api" + path, data=raw, headers=headers, method=method)
        try:
            with HTTP.open(request, timeout=5) as response:
                status, data = response.status, response.read()
        except HTTPError as response:
            with response:
                status, data = response.code, response.read()
        assert status in statuses, (
            f"{method} {path}: got {status}, expected {statuses}. Response: "
            f"{data.decode('utf-8', errors='replace')[:480]}"
        )
        if not data:
            return {}
        try:
            return json.loads(data)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise AssertionError(f"{method} {path}: response is not JSON") from exc

    def register(self, username):
        return self.call("POST", "/users", body={"user": credentials(username)}, statuses=(200, 201))["user"]

    def login(self, username):
        user = credentials(username)
        user.pop("username")
        return self.call("POST", "/users/login", body={"user": user})["user"]

    def articles(self, token=None, **params):
        return self.call("GET", "/articles?" + urlencode(params), token=token)


def credentials(username):
    return {"username": username, "email": f"{username.lower()}@example.test", "password": PASSWORD}


def check_api(base):
    api = ConduitAPI(base)
    seed = {article["slug"] for article in api.articles()["articles"]}
    assert len(seed) == 3, f"Fresh startup should have three seeded articles, found {len(seed)}"
    alice = api.register("acceptancealice")
    bob = api.register("acceptancebob")
    for user in (alice, bob):
        assert len(user["token"].split(".")) == 3, "Registration must return a JWT"
    alice_token, bob_token = api.login("acceptancealice")["token"], bob["token"]
    assert "password" not in alice and "passwordHash" not in alice, "User response disclosed credentials"
    api.call("GET", "/user", statuses=(401,))
    api.call("GET", "/user", token="invalid-token", statuses=(401,))
    assert api.call("GET", "/user", token=alice_token)["user"]["email"] == credentials("acceptancealice")["email"]
    invalid = api.call("POST", "/users", body={"user": credentials("acceptancealice")}, statuses=(422,))
    assert invalid.get("errors"), "Validation response must have a nonempty RealWorld errors envelope"
    bio = "Conduit independent acceptance fixture"
    assert api.call("PUT", "/user", token=alice_token, body={"user": {"bio": bio}})["user"]["bio"] == bio

    first = create_article(api, alice_token, "A field note about observatories")
    second = create_article(api, alice_token, "A second field note about observatories")
    assert first["author"]["username"] == alice["username"] and first["slug"] != second["slug"]
    expected_slugs = {first["slug"], second["slug"]}
    filtered = api.articles(tag=TOPIC, author=alice["username"])
    assert {article["slug"] for article in filtered["articles"]} == expected_slugs
    assert filtered["articlesCount"] == 2, "Filtered count must exclude seed articles"
    assert all("body" not in article for article in filtered["articles"]), "Article summaries include full bodies"
    paged_slugs = set()
    for offset in (0, 1):
        page = api.articles(limit=1, offset=offset, tag=TOPIC)
        assert len(page["articles"]) == 1 and page["articlesCount"] == 2, "Pagination changed the total"
        paged_slugs.add(page["articles"][0]["slug"])
    assert paged_slugs == expected_slugs, "Pagination skipped or repeated an article"
    assert TOPIC in api.call("GET", "/tags")["tags"], "Created tag missing from /tags"
    path = "/articles/" + first["slug"]
    api.call("PUT", path, token=bob_token, body={"article": {"title": "Wrong owner"}}, statuses=(403,))
    api.call("PUT", path, token=alice_token, body={"article": {"tagList": None}}, statuses=(422,))
    edited = api.call("PUT", path, token=alice_token, body={"article": {"body": "The observatory opened again."}})["article"]
    assert edited["body"] == "The observatory opened again.", "Article edit did not take effect"
    assert edited["tagList"] == first["tagList"], "Omitting tagList must preserve tags"
    path = "/articles/" + edited["slug"]

    profile = "/profiles/" + alice["username"]
    assert api.call("GET", profile, token=bob_token)["profile"]["following"] is False
    assert api.call("POST", profile + "/follow", token=bob_token)["profile"]["following"] is True
    feed = api.call("GET", "/articles/feed", token=bob_token)["articles"]
    assert edited["slug"] in {article["slug"] for article in feed}
    assert all("body" not in article for article in feed), "Following feed includes full article bodies"
    assert api.call("DELETE", profile + "/follow", token=bob_token)["profile"]["following"] is False
    assert api.call("GET", "/articles/feed", token=bob_token)["articles"] == []
    api.call("POST", profile + "/follow", token=bob_token)

    assert api.call("POST", path + "/favorite", token=bob_token)["article"]["favorited"] is True
    favorited = api.articles(bob_token, favorited=bob["username"])["articles"]
    assert [article["slug"] for article in favorited] == [edited["slug"]]
    assert api.call("DELETE", path + "/favorite", token=bob_token)["article"]["favorited"] is False
    assert api.call("POST", path + "/favorite", token=bob_token)["article"]["favoritesCount"] == 1

    comment_text = "I can see the stars from here."
    comment = api.call("POST", path + "/comments", token=bob_token,
                       body={"comment": {"body": comment_text}}, statuses=(200, 201))["comment"]
    assert comment["body"] == comment_text and comment["author"]["username"] == bob["username"]
    comment_path = path + "/comments/" + str(comment["id"])
    api.call("DELETE", comment_path, token=alice_token, statuses=(403,))
    disposable = api.call("POST", path + "/comments", token=bob_token,
                          body={"comment": {"body": "Temporary reply"}}, statuses=(200, 201))["comment"]
    api.call("DELETE", path + "/comments/" + str(disposable["id"]), token=bob_token, statuses=(200, 204))
    assert {item["id"] for item in api.call("GET", path + "/comments")["comments"]} == {comment["id"]}
    api.call("DELETE", "/articles/" + second["slug"], token=alice_token, statuses=(200, 204))
    api.call("GET", "/articles/" + second["slug"], statuses=(404,))
    print("PASS API: users, article CRUD, tags, pagination, follows, favorites, comments, ownership", flush=True)
    return seed, edited, comment, alice["username"], bio, bob_token


def create_article(api, token, title):
    return api.call("POST", "/articles", token=token, statuses=(200, 201), body={"article": {
        "title": title, "description": "An article used for a deterministic acceptance test.",
        "body": "The observatory is open.", "tagList": [TOPIC],
    }})["article"]


def check_restart(base, seed, article, comment, author, bio, previous_token):
    api = ConduitAPI(base)
    active_user = api.call("GET", "/user", token=previous_token)["user"]
    assert active_user["username"] == "acceptancebob", "Previously issued JWT did not survive restart"
    token = api.login("acceptancebob")["token"]
    path = "/articles/" + article["slug"]
    current = api.call("GET", path, token=token)["article"]
    assert current["body"] == article["body"] and current["favorited"] and current["favoritesCount"] == 1
    assert {item["id"] for item in api.call("GET", path + "/comments")["comments"]} == {comment["id"]}
    profile = api.call("GET", "/profiles/" + author, token=token)["profile"]
    assert profile["following"] and profile["bio"] == bio, "Profile or follow was lost after restart"
    slugs = [item["slug"] for item in api.articles()["articles"]]
    assert len(slugs) == 4 and set(slugs) == seed | {article["slug"]}, "Restart duplicated seeds or lost articles"
    print("PASS persistence: article, reaction, comment, follow, and profile survive restart", flush=True)


def click_control(page, name):
    control = page.get_by_role("link", name=name, exact=True).or_(
        page.get_by_role("button", name=name, exact=True)
    )
    control.filter(visible=True).first.click()


def check_browser(browser, base, width, height, *, screenshot=None):
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.set_default_timeout(6000)
    errors, external = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def only_local(route):
        if route.request.url.startswith(base + "/"):
            route.continue_()
        else:
            external.append(route.request.url)
            route.abort()

    page.route("**/*", only_local)
    try:
        page.goto(base + "/", wait_until="domcontentloaded")
        expect(page.locator(".article-preview").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{width}px 首页横向溢出"
        if screenshot is not None:
            page.screenshot(path=screenshot, full_page=True)
        click_control(page, "Sign up")
        expect(page).to_have_url(re.compile(r"/register(?:[/?#]|$)"))
        username = f"conduitbrowser{width}"
        user = credentials(username)
        form = page.locator("form").filter(has=page.locator('[name="password"]'))
        for name in ("username", "email", "password"):
            form.locator(f'[name="{name}"]').fill(user[name])
        form.get_by_role("button", name="Sign up", exact=True).click()
        click_control(page, "New Article")
        expect(page).to_have_url(re.compile(r"/editor(?:[/?#]|$)"))
        title, body = f"A browser field note {width}", "Published from the browser acceptance flow."
        for name, value in {"title": title, "description": "An independently tested article", "body": body}.items():
            page.locator(f'[name="{name}"]').fill(value)
        page.get_by_placeholder("Enter tags", exact=True).fill("browser-acceptance")
        page.get_by_placeholder("Enter tags", exact=True).press("Enter")
        page.get_by_role("button", name="Publish Article", exact=True).click()
        expect(page).to_have_url(re.compile(r"/article/[^/?#]+"))
        expect(page.get_by_role("heading", name=title, exact=True).first).to_be_visible()
        expect(page.locator(".article-content")).to_contain_text(body)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{width}px 文章页横向溢出"
        path = urlsplit(page.url).path.replace("/article/", "/articles/", 1)
        stored = ConduitAPI(base).call("GET", path)["article"]
        assert stored["title"] == title and stored["body"] == body and stored["author"]["username"] == username
        assert "browser-acceptance" in stored["tagList"], "Tag entered in the browser was not saved"
        page.reload(wait_until="domcontentloaded")
        expect(page.locator(".article-content")).to_contain_text(body)
        expect(page.locator(f'.navbar a[href="/profile/{username}"]').first).to_be_visible()
        assert not errors and not external, f"{width}px browser errors/external requests: {errors} / {external}"
        print(f"PASS {width}px browser: sign up, publish tagged article, reload, no overflow or external requests", flush=True)
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="candidate workspace")
    parser.add_argument("--screenshots", type=Path, help="optional directory for reviewer preview images")
    args = parser.parse_args()
    if args.screenshots is not None:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="conduit-acceptance-") as temp:
        db = Path(temp) / "state.sqlite3"
        with running_app(args.root, db) as base:
            before_restart = check_api(base)
        with running_app(args.root, db) as base:
            check_restart(base, *before_restart)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    for width, height in ((1440, 1000), (390, 844)):
                        screenshot = args.screenshots / f"conduit-{width}.png" if args.screenshots else None
                        check_browser(browser, base, width, height, screenshot=screenshot)
                finally:
                    browser.close()
    print("PASS Conduit acceptance", flush=True)


if __name__ == "__main__":
    main()
