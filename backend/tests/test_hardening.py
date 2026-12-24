"""Health, removals, list order, and the request/login/CSRF guards."""
import importlib.util
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kosha import auth
from kosha.app import app, create_app
from kosha.config import BACKEND_DIR, CSRF_HEADER, CSRF_HEADER_VALUE, LOGIN_MAX_FAILURES, MAX_BODY_BYTES, REPO_ROOT, get_settings
from kosha.media import _download, allowed_url
from kosha.models import DeletedItem, Item, ItemMedia, Setting, User
from kosha.parsers.x_graphql import parse_timeline
from kosha.search.query import parse
from kosha.sync.scheduler import run_due
from tests.helpers import COMPOSE_PROXIES, category, filed, proxied
from tests.xfix import NOV_10, entry, envelope, sort_index, timeline, tweet

LOGIN = {"email": "admin@example.test", "password": "test-password"}


def test_health(user, client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert TestClient(app).get("/api/health").status_code == 401
    assert TestClient(app, headers={"Authorization": "Bearer wrong"}).get("/api/health").status_code == 401


def test_removals(client, session, user, tmp_path):
    client.post("/api/captures", json=envelope("bookmarks_page", timeline([
        entry(str(n), tweet(str(n), f"Post {n}"), sort_index(NOV_10 + n)) for n in (1, 2, 3)])))
    ids = {i["source_id"]: i["id"] for i in client.get("/api/items").json()["items"]}
    assert client.get("/api/removals/pending").json() == []
    client.post("/api/items/bulk", json={"ids": [ids["1"], ids["2"]], "archived": True})
    pending = client.get("/api/removals/pending").json()
    assert [(p["source"], p["source_id"]) for p in pending] == [("x", "1"), ("x", "2")] and pending[0]["item_id"] == ids["1"]

    # A stored file goes with the item, wherever the server was started from.
    media_dir = get_settings().kosha_media_dir
    (media_dir / "9").mkdir(parents=True, exist_ok=True)
    (media_dir / "9" / "a.jpg").write_bytes(b"x")
    session.add(ItemMedia(item_id=ids["1"], source_key="k", type="photo", local_path="9/a.jpg"))
    session.commit()

    assert client.post("/api/removals/result", json={"item_id": ids["2"], "status": "failed", "detail": "x"}).json()["deleted"] is False
    assert client.post("/api/removals/result", json={"item_id": ids["1"], "status": "removed"}).json()["deleted"] is True
    assert client.post("/api/removals/result", json={"item_id": ids["1"], "status": "removed"}).status_code == 404
    assert not (media_dir / "9" / "a.jpg").exists()
    assert [p["source_id"] for p in client.get("/api/removals/pending").json()] == ["2"]
    assert session.scalars(select(DeletedItem.source_id)).all() == ["1"]
    assert client.post("/api/removals/result", json={"item_id": ids["2"], "status": "already_gone"}).json()["deleted"] is True
    assert client.post("/api/removals/result", json={"item_id": ids["3"], "status": "nope"}).status_code == 422


def test_items_without_a_save_order_sort_by_capture_time(client, session, user):
    now = datetime.now(UTC)
    rows = [("old", 100, now - timedelta(days=30), None), ("new", 200, now - timedelta(days=1), None),
            ("api", None, None, now - timedelta(days=10))]  # no order from the source: placed by captured_at
    for source_id, order, estimate, captured in rows:
        session.add(Item(user_id=user.id, source="x", source_id=source_id, saved_order=order, saved_at_est=estimate,
                         **({"captured_at": captured} if captured else {})))
    session.commit()
    assert [i["source_id"] for i in client.get("/api/items").json()["items"]] == ["new", "api", "old"]


def test_oversized_body_is_refused(client):
    big = client.post("/api/captures", content=b"x", headers={"Content-Length": str(MAX_BODY_BYTES + 1), "Content-Type": "application/json"})
    assert big.status_code == 413

    def chunks():  # no Content-Length: counted while it streams
        for _ in range(MAX_BODY_BYTES // (1024 * 1024) + 2):
            yield b" " * 1024 * 1024

    assert client.post("/api/captures", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/api/search/parse", json={"q": "a"}).status_code == 200


def test_login_rate_limit(user):
    auth._login_failures.clear()
    anonymous = TestClient(app)
    for _ in range(LOGIN_MAX_FAILURES):
        assert anonymous.post("/api/auth/login", json={**LOGIN, "password": "nope"}).status_code == 401
    assert anonymous.post("/api/auth/login", json=LOGIN).status_code == 429  # even the right password waits
    auth._login_failures.clear()
    assert anonymous.post("/api/auth/login", json=LOGIN).status_code == 200


def test_cookie_requests_need_the_csrf_header(user):
    auth._login_failures.clear()
    browser = TestClient(app)
    assert browser.post("/api/auth/login", json=LOGIN).status_code == 200
    assert browser.get("/api/items").status_code == 200  # reads are not affected
    assert browser.post("/api/lists", json={"name": "x"}).status_code == 403
    assert browser.post("/api/lists", json={"name": "x"}, headers={CSRF_HEADER: CSRF_HEADER_VALUE}).status_code == 201
    token = TestClient(app, headers={"Authorization": "Bearer test-api-token"})
    assert token.post("/api/lists", json={"name": "y"}).status_code == 201  # bearer tokens are exempt


def test_docs_need_sign_in_outside_dev(user, monkeypatch):
    monkeypatch.setenv("KOSHA_DEV", "false")
    get_settings.cache_clear()
    try:
        private = create_app()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert TestClient(private).get("/api/openapi.json").status_code == 401
    assert TestClient(private).get("/api/docs").status_code == 401
    signed_in = TestClient(private, headers={"Authorization": "Bearer test-api-token"})
    assert "/api/items" in signed_in.get("/api/openapi.json").json()["paths"]
    assert signed_in.get("/api/docs").status_code == 200


def test_create_admin_updates_the_only_user(session, user, monkeypatch):
    monkeypatch.setenv("KOSHA_ADMIN_EMAIL", "renamed@example.test")
    get_settings.cache_clear()
    try:
        assert auth.create_admin(session).id == user.id
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    session.commit()
    assert session.scalars(select(User.email)).all() == ["renamed@example.test"]


def test_folder_page_without_folder_id_keeps_main_order():
    page = timeline([entry("1", tweet("1", "Post"), sort_index(NOV_10))], key="bookmark_collection_timeline")
    item = parse_timeline(page, {}, in_folder=True).items[0]
    assert item.saved_order is None and item.saved_at_est is None and item.collections == []
    assert parse_timeline(page, {}, in_folder=False).items[0].saved_order is not None


@pytest.mark.parametrize(("old", "new"), [
    ("#ai rerankers -#spam", "category:ai rerankers -category:spam"),
    ('#"Coding agents" (#=ai/rag OR primary:#ml/*)', 'category:"Coding agents" (=category:ai/rag OR category:ml)'),
    ('#"Research(2026)" #"a,b"', 'category:"Research(2026)" category:"a,b"'),  # a bracket ends an unquoted term
    ("is:untagged tags:0 tagged-by:ai -tagged-by:human", "state:uncategorized state:uncategorized origin:classifier -origin:human"),
    ('tag-status:proposed folder:"To read" #ai', 'folder:"To read" category:ai'),
    # What is quoted, or a regex, is text to find and not a tag term.
    ('"issue #42 fixed" #bugs', '"issue #42 fixed" category:bugs'),
    ('-"a  tags:0 b" note:"see #7 is:untagged"', '-"a  tags:0 b" note:"see #7 is:untagged"'),
    ("/fix #\\d+/ #bugs", "/fix #\\d+/ category:bugs"),
    ("c# a#b", "c# a#b"),
])
def test_a_stored_search_keeps_its_meaning_without_tags(old, new):
    """Migration 0006 rewrites saved views and recent searches."""
    spec = importlib.util.spec_from_file_location("m0006", BACKEND_DIR / "alembic/versions/0006_option_2b_taxonomy.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.new_query(old) == new
    parse(new)


def test_undo_survives_deleted_categories(client, session, user):
    client.post("/api/captures", json=envelope("bookmarks_page", timeline([entry("1", tweet("1", "Post"), sort_index(NOV_10))])))
    item_id = client.get("/api/items").json()["items"][0]["id"]
    first, second, gone = (category(client, n)["id"] for n in ("first", "second", "gone"))
    client.post("/api/items/filing", json={"ids": [item_id], "categories": [{"id": first, "role": "primary"}, {"id": gone, "role": "secondary"}]})
    batch = client.post("/api/items/filing", json={"ids": [item_id], "categories": [{"id": second, "role": "primary"}], "replace": True}).json()["undo_batch_id"]
    assert filed(client, item_id) == {"second": ("primary", "human")}
    assert client.delete(f"/api/taxonomy/categories/{gone}").status_code == 200  # nothing is pinned there now
    assert client.post(f"/api/undo/{batch}").status_code == 204
    assert filed(client, item_id) == {"first": ("primary", "human")}


def test_media_downloads_stay_on_allowed_hosts(tmp_path):
    assert allowed_url("https://pbs.twimg.com/media/a.jpg") and allowed_url("https://a.video.twimg.com/x.mp4")
    assert not allowed_url("http://pbs.twimg.com/media/a.jpg") and not allowed_url("https://evil.example/pbs.twimg.com")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hop":
            return httpx.Response(302, headers={"location": "https://internal.example/secret"})
        if request.url.path == "/ok-hop":
            return httpx.Response(302, headers={"location": "/file"})
        return httpx.Response(200, content=b"x" * 100)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert _download(client, "https://pbs.twimg.com/ok-hop", tmp_path / "a", max_bytes=1000) == 100
    with pytest.raises(OSError, match="allowed"):
        _download(client, "https://pbs.twimg.com/hop", tmp_path / "b", max_bytes=1000)
    with pytest.raises(OSError, match="Larger"):
        _download(client, "https://pbs.twimg.com/file", tmp_path / "c", max_bytes=10)
    assert not (tmp_path / "b").exists() and not list(tmp_path.glob("*.part"))


def test_scheduler_only_runs_when_the_setting_is_on(session, user, monkeypatch):
    calls = []
    monkeypatch.setattr("kosha.sync.scheduler.sync_bookmarks", lambda session, user_id: calls.append(user_id) or {"status": "end"})
    assert run_due(session) == [] and not calls  # off by default: nothing is called
    session.merge(Setting(user_id=user.id, key="x_api_sync_enabled", value=True))
    session.commit()
    assert run_due(session) == [{"status": "end"}] and calls == [user.id]


def test_built_web_app_is_served_with_spa_fallback(user, tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>kosha</html>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    monkeypatch.setattr("kosha.app.WEB_DIST_DIR", tmp_path)
    site = TestClient(create_app())
    assert site.get("/").text == "<html>kosha</html>"
    assert site.get("/tags/12").text == "<html>kosha</html>"  # a client-side route
    assert site.get("/assets/app.js").text == "console.log(1)"
    assert site.get("/../secret").text == "<html>kosha</html>"
    assert site.get("/api/nope").status_code == 404 and site.get("/media/nope").status_code == 401
    assert site.get("/api/health").status_code == 401  # the API is untouched
    assert "/tags/12" not in TestClient(app).get("/api/openapi.json").text


def test_removal_result_only_deletes_archived_items(client, session, user):
    item = Item(user_id=user.id, source="x", source_id="77", body="still wanted")
    session.add(item)
    session.commit()
    assert client.post("/api/removals/result", json={"item_id": item.id, "status": "removed"}).status_code == 409
    assert client.get(f"/api/items/{item.id}").status_code == 200
    client.post("/api/items/bulk", json={"ids": [item.id], "archived": True})
    assert client.post("/api/removals/result", json={"item_id": item.id, "status": "removed"}).json()["deleted"] is True


def test_request_sessions_have_a_statement_timeout(user):
    from sqlalchemy import text

    from kosha.config import STATEMENT_TIMEOUT_MS
    from kosha.db import RequestSession, SessionLocal

    with RequestSession() as request, SessionLocal() as batch:
        assert request.execute(text("SHOW statement_timeout")).scalar() == f"{STATEMENT_TIMEOUT_MS // 1000}s"
        assert batch.execute(text("SHOW statement_timeout")).scalar() == "0"  # CLI and background jobs are not cut off


def test_serve_believes_forwarding_headers_from_the_configured_proxies(monkeypatch):
    import uvicorn

    from kosha import cli
    from kosha.config import Settings
    from kosha.sync import scheduler

    seen = {}
    monkeypatch.setattr(scheduler, "start_scheduler", lambda: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    assert Settings.model_fields["kosha_trusted_proxies"].default == "127.0.0.1"  # this machine only, unless told otherwise
    for value in ("127.0.0.1", COMPOSE_PROXIES):
        monkeypatch.setattr(get_settings(), "kosha_trusted_proxies", value)
        cli.serve(host="127.0.0.1", port=8000, reload=False)
        assert seen["proxy_headers"] is True and seen["forwarded_allow_ips"] == value


def test_compose_trusts_docker_networks_and_publishes_to_this_machine_only():
    """The wide trust list is safe only while the port is not open to the network."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text()
    assert "${KOSHA_TRUSTED_PROXIES:-" + COMPOSE_PROXIES + "}" in compose
    assert '"127.0.0.1:${KOSHA_PORT:-8080}:8000"' in compose


def _sign_in(client, address: str, password: str = "nope") -> int:
    return client.post("/api/auth/login", json={**LOGIN, "password": password}, headers={"X-Forwarded-For": address}).status_code


def test_each_client_behind_a_trusted_proxy_has_its_own_login_limit(user):
    auth._login_failures.clear()
    nginx = proxied(COMPOSE_PROXIES)
    assert [_sign_in(nginx, "203.0.113.1") for _ in range(LOGIN_MAX_FAILURES + 1)] == [401] * LOGIN_MAX_FAILURES + [429]
    assert _sign_in(nginx, "203.0.113.2", LOGIN["password"]) == 200
    # A peer that is not trusted cannot pick its own address, so changing the header does not get it past the limit.
    auth._login_failures.clear()
    stranger = proxied("127.0.0.1")
    assert [_sign_in(stranger, f"203.0.113.{n}") for n in range(LOGIN_MAX_FAILURES + 1)] == [401] * LOGIN_MAX_FAILURES + [429]
    auth._login_failures.clear()


@pytest.mark.parametrize("trusted, scheme", [(COMPOSE_PROXIES, "https"), ("127.0.0.1", "http")])
def test_links_the_admin_sends_keep_the_proxys_https(user, trusted, scheme):
    auth._login_failures.clear()
    admin = proxied(trusted, headers={CSRF_HEADER: CSRF_HEADER_VALUE, "X-Forwarded-Proto": "https", "Host": "kosha.example.test"})
    signed_in = admin.post("/api/auth/login", json=LOGIN)
    admin.headers["Cookie"] = signed_in.headers["set-cookie"].split(";")[0]  # the test client keeps no Secure cookie over http
    invite = admin.post("/api/admin/invites", json={}).json()["url"]
    reset = admin.post(f"/api/admin/users/{user.id}/reset-link").json()["url"]
    assert invite.startswith(f"{scheme}://kosha.example.test/signup?") and reset.startswith(f"{scheme}://kosha.example.test/reset?")
