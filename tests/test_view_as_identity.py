"""View As in Project Planning: a hub administrator viewing as someone sees what that person's role sees, and can change nothing."""
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app import hub_identity as hub
from tests.hub_caps import caps_header
from tests.test_project_scope import origin_of, program  # noqa: F401  (the program fixture)

HUB_URL = "http://hub/revops/internal/auth?app=strategy"
PEOPLE = {"rep@example.com": "reporter", "power@example.com": "contributor", "ed@example.com": "editor", "none@example.com": None}


@pytest.fixture()
def hub_mode(monkeypatch):
    """A hub that knows View As: cookie 'sid=admin:boss@example.com' is a hub administrator, anything else is not one.
    `as=<email>` is answered from PEOPLE, marked view only, for an administrator and refused (403) for anyone else.
    The cookie 'sid=oldhub:...' is answered by a hub that ignores `as` (as the hub did before View As)."""
    monkeypatch.setattr(type(hub.settings), "hub_auth_url", property(lambda self: HUB_URL))
    hub._cache.clear()
    calls = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, headers=None):
            calls.append(url)
            query = parse_qs(urlparse(url).query)
            role, email = (headers or {}).get("cookie", "sid=:")[4:].split(":", 1)
            viewed = (query.get("as") or [None])[0]
            if viewed and role != "oldhub":
                if role != "admin":
                    return httpx.Response(403)
                if PEOPLE.get(viewed) is None:
                    return httpx.Response(403)
                return httpx.Response(200, headers={"X-User-Email": viewed, "X-App-Role": PEOPLE[viewed], "X-Capabilities": caps_header(PEOPLE[viewed]), "X-View-Only": "1"})
            return httpx.Response(200, headers={"X-User-Email": email, "X-App-Role": "admin" if role in ("admin", "oldhub") else role,
                                                               "X-Capabilities": caps_header("admin" if role in ("admin", "oldhub") else role)})

    monkeypatch.setattr(hub.httpx, "AsyncClient", FakeAsyncClient)
    yield calls
    hub._cache.clear()


def signed_in(client, role, email="boss@example.com"):
    client.cookies.clear()
    client.cookies.set("sid", f"{role}:{email}")
    return client


def viewing(person):
    return {"X-View-As": person}


def test_the_hub_is_asked_for_the_viewed_person_and_the_page_shows_their_role(client, program, hub_mode):
    signed_in(client, "admin")
    assert client.get("/p/alpha/dashboard").status_code == 200                      # the administrator's own view
    assert client.get("/p/alpha/dashboard", headers=viewing("rep@example.com")).status_code == 403   # a reporter opens no page
    assert any("as=rep%40example.com" in url and "project=alpha" in url for url in hub_mode)


def test_a_reporter_viewed_still_gets_their_about_page_calls(client, program, hub_mode):
    signed_in(client, "admin")
    assert client.get("/p/alpha/api/inbox/mine", headers=viewing("rep@example.com")).status_code == 200
    assert client.get("/p/alpha/api/about/html", headers=viewing("rep@example.com")).status_code == 200


def test_a_contributor_viewed_reads_the_features_page_but_nothing_else(client, program, hub_mode):
    signed_in(client, "admin")
    assert client.get("/p/alpha/features", headers=viewing("power@example.com")).status_code == 200
    assert client.get("/p/alpha/dashboard", headers=viewing("power@example.com")).status_code == 403


@pytest.mark.parametrize("person", ["rep@example.com", "power@example.com"])
def test_nothing_can_be_changed_while_viewing(client, program, hub_mode, person):
    signed_in(client, "admin")
    sent = client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "filed while viewing"}, headers=viewing(person))
    assert sent.status_code == 403 and "Viewing as someone" in sent.json()["detail"]
    assert client.patch("/p/alpha/api/features/1.1.2", json={"notes": "x"}, headers=viewing(person)).status_code == 403
    assert client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "own"}).status_code in (200, 201)   # the administrator's own still works


def test_a_read_only_post_is_still_allowed_and_an_editors_edit_is_not(client, program, hub_mode):
    signed_in(client, "admin")
    assert client.post("/p/alpha/api/markdown/preview", json={"content": "# hi"}, headers=viewing("ed@example.com")).status_code == 200
    assert client.patch("/p/alpha/api/features/1.1.2", json={"notes": "x"}, headers=viewing("ed@example.com")).status_code == 403


def test_only_a_hub_administrator_can_view_as_someone(client, program, hub_mode):
    signed_in(client, "viewer", "ada@example.com")
    assert client.get("/p/alpha/api/inbox/mine", headers=viewing("rep@example.com")).status_code == 403


def test_a_person_with_no_role_in_the_project_is_refused(client, program, hub_mode):
    signed_in(client, "admin")
    assert client.get("/p/alpha/api/inbox/mine", headers=viewing("none@example.com")).status_code == 403


def test_a_hub_that_does_not_know_view_as_is_never_taken_for_the_administrators_own_session(client, program, hub_mode):
    signed_in(client, "oldhub")
    r = client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "must not be filed as the administrator"}, headers=viewing("rep@example.com"))
    assert r.status_code == 403


def test_a_viewed_verdict_is_not_served_to_the_administrators_own_requests(client, program, hub_mode):
    signed_in(client, "admin")
    client.get("/p/alpha/api/inbox/mine", headers=viewing("rep@example.com"))
    assert client.get("/p/alpha/dashboard").status_code == 200
    assert client.get("/p/alpha/dashboard", headers=viewing("rep@example.com")).status_code == 403
