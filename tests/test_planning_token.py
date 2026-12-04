"""An app's server speaks for a person with a token the hub signed: the hub's signature is the only trust anchor."""
import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import hub_identity as hub
from app import planning_token
from app.routers import api as api_module
from tests.hub_caps import CAPABILITIES
from tests.test_hub_identity import hub_mode  # noqa: F401
from tests.test_project_scope import origin_of, program, remote_text  # noqa: F401

KEY = Ed25519PrivateKey.generate()
OTHER = Ed25519PrivateKey.generate()
ADA = "ada@example.com"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


PUBLIC = _b64(KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def mint(role="contributor", project="alpha", email=ADA, key=KEY, caps=None, vo=False, iat=None, exp=None, **claims):
    now = int(time.time())
    body = {"iss": "hub", "aud": "planning", "sub": email, "project": project,
            "caps": sorted(CAPABILITIES[role]) if caps is None else caps, "vo": vo,
            "iat": now if iat is None else iat, "exp": now + 120 if exp is None else exp, "jti": "x"}
    body.update(claims)
    head = f"v1.{_b64(json.dumps(body).encode())}"
    return f"{head}.{_b64(key.sign(head.encode()))}"


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(type(hub.settings), "hub_planning_public_key", property(lambda self: PUBLIC))
    api_module._submit_log.clear()


def tok(token):
    return {"X-Planning-Token": token}


def test_a_contributors_token_opens_features_and_bugs_without_asking_the_hub(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    assert client.get("/p/alpha/features", headers=tok(mint())).status_code == 200
    assert client.get("/p/alpha/bugs", headers=tok(mint())).status_code == 200
    assert hub_mode == []


def test_a_token_submits_as_the_person_and_reads_only_their_items(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    r = client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "Export fails"}, headers=tok(mint()))
    assert r.status_code == 201, r.text
    mine = client.get("/p/alpha/api/inbox/mine", headers=tok(mint())).json()
    assert [i["title"] for i in mine] == ["Export fails"]
    assert client.get("/p/alpha/api/inbox/mine", headers=tok(mint(email="bob@example.com"))).json() == []


def test_a_reporter_token_can_report_bugs_and_nothing_else(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    t = tok(mint("reporter"))
    assert client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "x"}, headers=t).status_code == 201
    assert client.post("/p/alpha/api/inbox", json={"type": "feature", "title": "y"}, headers=t).status_code == 403
    assert client.get("/p/alpha/features", headers=t).status_code == 403
    assert client.get("/p/alpha/bugs", headers=t).status_code == 403


def test_a_token_is_good_for_its_own_project_only(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    assert client.get("/p/beta/features", headers=tok(mint(project="alpha"))).status_code == 401


@pytest.mark.parametrize("kind", ["forged", "expired", "future", "too long", "wrong audience", "wrong issuer", "garbage", "tampered"])
def test_a_token_that_is_not_the_hubs_is_refused(client, program, hub_mode, kind):  # noqa: F811
    client.cookies.clear()
    now = int(time.time())
    token = {"forged": lambda: mint(key=OTHER), "expired": lambda: mint(iat=now - 300, exp=now - 100),
             "future": lambda: mint(iat=now + 300, exp=now + 420), "too long": lambda: mint(exp=now + 3600),
             "wrong audience": lambda: mint(aud="other"), "wrong issuer": lambda: mint(iss="app"),
             "garbage": lambda: "nope", "tampered": lambda: mint().replace(".", ".A", 1)}[kind]()
    assert client.get("/p/alpha/features", headers=tok(token)).status_code == 401


def test_an_app_cannot_widen_a_person_through_the_token(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    t = tok(mint(caps=["planning.read", "planning.write", "planning.manage"]))
    assert client.get("/p/alpha/dashboard", headers=t).status_code == 401      # none of the limited capabilities
    t = tok(mint(caps=sorted(CAPABILITIES["contributor"]) + ["planning.read", "planning.write"]))
    assert client.get("/p/alpha/dashboard", headers=t).status_code == 403      # extra claims are ignored
    assert client.patch("/p/alpha/api/features/1.1.2", json={"notes": "x"}, headers=t).status_code == 403


def test_a_view_only_token_changes_nothing(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    t = tok(mint(vo=True))
    assert client.get("/p/alpha/features", headers=t).status_code == 200
    assert client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "x"}, headers=t).status_code == 403


def test_a_token_reaches_no_unscoped_page(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    for url in ("/p", "/work", "/dashboard", "/features"):
        assert client.get(url, headers=tok(mint())).status_code == 403, url


def test_tokens_are_ignored_until_the_hubs_key_is_configured(client, program, hub_mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(hub.settings), "hub_planning_public_key", property(lambda self: ""))
    client.cookies.clear()
    assert client.get("/p/alpha/features", headers=tok(mint())).status_code == 401


def test_the_token_verifier_names_why_in_its_error():
    with pytest.raises(planning_token.TokenError, match="another project"):
        planning_token.verify(mint(project="alpha"), "beta")


def test_the_pages_as_data_for_a_token(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    t = tok(mint())
    feats = client.get("/p/alpha/api/limited/features", headers=t)
    assert feats.status_code == 200 and feats.json()["features"] and feats.json()["mine"] == []
    assert {"active", "closed", "mine"} <= set(client.get("/p/alpha/api/limited/bugs", headers=t).json())
    r = tok(mint("reporter"))
    assert client.get("/p/alpha/api/limited/features", headers=r).status_code == 403
    assert client.get("/p/alpha/api/limited/bugs", headers=r).status_code == 403


def test_the_data_follows_the_same_bug_visibility_as_the_page(client, program, hub_mode):  # noqa: F811
    client.cookies.clear()
    bugs = client.get("/p/alpha/api/limited/bugs", headers=tok(mint())).json()
    assert all(b["wbs_ref"] or False for b in bugs["active"]) or bugs["active"] == []
    assert all(b["notes"] == "" for b in bugs["active"])       # nobody's own items yet, so no Notes show
