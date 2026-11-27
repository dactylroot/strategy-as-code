"""The forge layer: GitHub unchanged, Forgejo through the same operations (issues, pull requests, assets, webhooks, git credential)."""
import hashlib
import hmac
import json
from pathlib import Path

import httpx
import pytest

from app import forge as forge_mod
from app import github_issues, poller
from app import pullrequest as pr
from app.forge import Forge, Forgejo, get_forge
from app.manifest import ProjectSpec
from app.models import BugItem, BugSeverity, BugStatus
from app.registry import Registry, _token_env
from tests.test_poller import program, origin_of, sign  # noqa: F401
from tests.test_registry_writer import clone_of  # noqa: F401

FORGEJO_ENV = {"FORGE_KIND": "forgejo", "FORGE_URL": "https://forge.example.com"}


@pytest.fixture()
def forgejo(monkeypatch):
    for k, v in FORGEJO_ENV.items():
        monkeypatch.setenv(k, v)
    return get_forge()


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data if data is not None else {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=self)


# ── configuration ────────────────────────────────────────────────────────────

def test_github_is_the_default():
    f = get_forge({})
    assert type(f) is Forge and f.api_url == "https://api.github.com" and f.host == "github.com"


def test_forgejo_needs_its_address_and_derives_the_api_root():
    with pytest.raises(ValueError, match="FORGE_URL"):
        get_forge({"FORGE_KIND": "forgejo"})
    f = get_forge(FORGEJO_ENV)
    assert isinstance(f, Forgejo) and f.api_url == "https://forge.example.com/api/v1"
    assert get_forge({**FORGEJO_ENV, "FORGE_API_URL": "https://api.example.com/v1"}).api_url == "https://api.example.com/v1"
    with pytest.raises(ValueError, match="FORGE_KIND"):
        get_forge({"FORGE_KIND": "gitlab"})


def test_repo_ref_follows_the_configured_forge():
    github, forgejo = get_forge({}), get_forge({**FORGEJO_ENV, "FORGE_HOSTS": "forge-alias"})
    assert github.repo_ref("https://github.com/o/r.git") == ("o", "r") and github.repo_ref("git@github.com:o/r") == ("o", "r")
    assert github.repo_ref("https://forge.example.com/o/r.git") is None
    assert forgejo.repo_ref("https://forge.example.com/cory/revenue-funnel.git") == ("cory", "revenue-funnel")
    assert forgejo.repo_ref("https://forge.example.com:3000/cory/x") == ("cory", "x")   # the port is ignored: ssh and web ports differ
    assert forgejo.repo_ref("ssh://git@forge.example.com:2222/cory/x.git") == ("cory", "x")
    assert forgejo.repo_ref("git@forge.example.com:cory/x.git") == ("cory", "x")
    assert forgejo.repo_ref("forge-alias:cory/x.git") == ("cory", "x")             # an ssh alias named in FORGE_HOSTS
    assert forgejo.repo_ref("https://github.com/o/r.git") is None and forgejo.repo_ref("/srv/git/alpha.git") is None


# ── the credential git presents ──────────────────────────────────────────────

def test_github_git_credential_is_unchanged():
    env = _token_env({"GIT_TOKEN": "tok"})
    assert env["GIT_CONFIG_COUNT"] == "1" and env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: basic ")


def test_forgejo_git_credential_names_the_forge_user_and_its_tls_trust():
    env = _token_env({"GIT_TOKEN": "tok", "GIT_USERNAME": "cory", "FORGE_TLS_VERIFY": "/etc/ca.pem", **FORGEJO_ENV, "GIT_CONFIG_COUNT": "1"})
    pairs = {env[f"GIT_CONFIG_KEY_{n}"]: env[f"GIT_CONFIG_VALUE_{n}"] for n in range(1, int(env["GIT_CONFIG_COUNT"]))}
    assert pairs["http.https://forge.example.com/.sslCAInfo"] == "/etc/ca.pem"
    import base64
    assert pairs["http.https://forge.example.com/.extraheader"] == "Authorization: basic " + base64.b64encode(b"cory:tok").decode()
    assert int(env["GIT_CONFIG_COUNT"]) == 3                                         # appended after the one already there
    off = _token_env({"GIT_TOKEN": "tok", "FORGE_TLS_VERIFY": "false", **FORGEJO_ENV})
    assert "false" in off.values()
    assert _token_env({**FORGEJO_ENV}) == {}                                          # no token, no credential


# ── issues ───────────────────────────────────────────────────────────────────

@pytest.fixture()
def configured(monkeypatch, tmp_path):
    import app.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "_runtime_project_dir", tmp_path)
    monkeypatch.setattr(cfg_mod._base, "github_repo", "cory/widgets")
    monkeypatch.setattr(cfg_mod._base, "git_token", "tok")


def _bug(**kw):
    base = dict(id=1, title="Broke", severity=BugSeverity.high, status=BugStatus.open, notes="It broke.")
    return BugItem(**{**base, **kw})


def test_forgejo_issue_is_created_with_label_ids_that_exist_first(forgejo, configured, monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None, **kw):
        calls.append(("GET", url, params, headers))
        return _Resp(200, [{"name": "bug", "id": 3}] if params["page"] == 1 else [])

    def fake_post(url, json=None, headers=None, timeout=None, **kw):
        calls.append(("POST", url, json, headers))
        if url.endswith("/labels"):
            return _Resp(201, {"id": 9, "name": json["name"]})
        return _Resp(201, {"number": 42})

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)
    assert github_issues._create_issue(_bug(owner="Ada")) == "42"
    made_label = next(c for c in calls if c[0] == "POST" and c[1].endswith("/labels"))
    assert made_label[2] == {"name": "severity-high", "color": "d93f0b"}
    issue = next(c for c in calls if c[0] == "POST" and c[1].endswith("/issues"))
    assert issue[1] == "https://forge.example.com/api/v1/repos/cory/widgets/issues"
    assert issue[2]["labels"] == [9] and "**Reported by:** Ada" in issue[2]["body"]
    assert issue[3]["Authorization"] == "token tok"


def test_forgejo_existing_label_is_reused_not_recreated(forgejo, configured, monkeypatch):
    posted = []
    monkeypatch.setattr(httpx, "get", lambda url, params=None, **kw: _Resp(200, [{"name": "severity-high", "id": 5}] if params["page"] == 1 else []))
    monkeypatch.setattr(httpx, "post", lambda url, json=None, **kw: (posted.append(url), _Resp(201, {"number": 1}))[1])
    github_issues._create_issue(_bug())
    assert posted == ["https://forge.example.com/api/v1/repos/cory/widgets/issues"]


def test_forgejo_listing_pages_until_an_empty_page_and_asks_for_issues_only(forgejo, configured, monkeypatch):
    seen = []
    marker = github_issues._dedup_marker

    def fake_get(url, params=None, headers=None, timeout=None, **kw):
        seen.append(params)
        pages = {1: [{"number": 1, "state": "open", "body": marker(7)}], 2: [{"number": 2, "state": "closed", "body": marker(8)}], 3: []}
        return _Resp(200, pages[params["page"]])      # each page is shorter than a "full" one: only the empty page ends the listing

    monkeypatch.setattr(httpx, "get", fake_get)
    assert github_issues._scan_mirrored_issues() == {7: {"number": "1", "state": "open"}, 8: {"number": "2", "state": "closed"}}
    assert [p["page"] for p in seen] == [1, 2, 3] and all(p["type"] == "issues" and p["state"] == "all" for p in seen)


def test_github_listing_still_stops_on_a_short_page(configured, monkeypatch):
    pages = []

    def fake_get(url, params=None, headers=None, timeout=None):
        pages.append(params["page"])
        return _Resp(200, [{"number": 1, "state": "open", "body": github_issues._dedup_marker(1)}])

    monkeypatch.setattr(httpx, "get", fake_get)
    assert github_issues._scan_mirrored_issues() == {1: {"number": "1", "state": "open"}} and pages == [1]


def test_forgejo_closes_without_a_state_reason(forgejo, configured, monkeypatch):
    sent = {}
    monkeypatch.setattr(httpx, "patch", lambda url, json=None, headers=None, timeout=None, **kw: (sent.update(url=url, json=json), _Resp(200))[1])
    github_issues._close_issue("12", 3)
    assert sent == {"url": "https://forge.example.com/api/v1/repos/cory/widgets/issues/12", "json": {"state": "closed"}}


def test_github_closes_with_its_state_reason(configured, monkeypatch):
    sent = {}
    monkeypatch.setattr(httpx, "patch", lambda url, json=None, headers=None, timeout=None: (sent.update(url=url, json=json), _Resp(200))[1])
    github_issues._close_issue("12", 3)
    assert sent["url"] == "https://api.github.com/repos/cory/widgets/issues/12" and sent["json"]["state_reason"] == "completed"


def test_forgejo_screenshot_goes_up_as_multipart_to_the_api_host(forgejo, configured, monkeypatch, tmp_path):
    shot = tmp_path / "bug_3.png"
    shot.write_bytes(b"\x89PNG")
    monkeypatch.setattr(github_issues, "_asset_release_id", lambda: 11)
    monkeypatch.setattr(httpx, "get", lambda url, headers=None, timeout=None, **kw: _Resp(200, []))
    sent = {}

    def fake_post(url, params=None, files=None, headers=None, timeout=None, **kw):
        sent.update(url=url, params=params, files=files, headers=headers)
        return _Resp(201, {"browser_download_url": "https://forge.example.com/attachments/abc"})

    monkeypatch.setattr(httpx, "post", fake_post)
    assert github_issues._upload_screenshot_asset(3, shot) == "https://forge.example.com/attachments/abc"
    assert sent["url"] == "https://forge.example.com/api/v1/repos/cory/widgets/releases/11/assets" and sent["params"] == {"name": "bug-3.png"}
    assert sent["files"]["attachment"] == ("bug-3.png", b"\x89PNG", "image/png") and sent["headers"]["Authorization"] == "token tok"


def test_a_configured_ca_bundle_reaches_every_api_call(configured, monkeypatch):
    monkeypatch.setenv("FORGE_KIND", "forgejo")
    monkeypatch.setenv("FORGE_URL", "https://forge.example.com")
    monkeypatch.setenv("FORGE_TLS_VERIFY", "/etc/ca.pem")
    got = {}
    monkeypatch.setattr(httpx, "get", lambda url, params=None, headers=None, timeout=None, **kw: (got.update(kw), _Resp(200, []))[1])
    github_issues._scan_mirrored_issues()
    assert got == {"verify": "/etc/ca.pem"}


# ── pull requests ────────────────────────────────────────────────────────────

def _forgejo_client(handler):
    return httpx.Client(base_url="https://forge.example.com/api/v1", transport=httpx.MockTransport(handler))


@pytest.fixture()
def forgejo_project(forgejo):
    return Registry([ProjectSpec(key="f", repo="https://forge.example.com/cory/plan.git", mode="branch")]).get("f")


def test_forgejo_pull_request_is_found_by_branch_since_its_list_has_no_filter(forgejo_project):
    calls = []
    other = {"number": 4, "html_url": "https://forge.example.com/cory/plan/pulls/4", "head": {"ref": "feature"}, "base": {"ref": "main"}}
    mine = {"number": 9, "html_url": "https://forge.example.com/cory/plan/pulls/9", "head": {"ref": "planning"}, "base": {"ref": "main"}}

    def handler(request):
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, dict(request.url.params), body))
        if request.method == "GET":
            return httpx.Response(200, json={"1": [other], "2": [mine], "3": []}[request.url.params["page"]])
        return httpx.Response(200, json={})

    made = pr.ensure_pull_request(forgejo_project, "main", ["a (Ada)"], client=_forgejo_client(handler))
    assert made == pr.PullRequest(9, mine["html_url"], False)
    assert [c[2]["page"] for c in calls if c[0] == "GET"] == ["1", "2", "3"] and all(c[2]["state"] == "open" for c in calls if c[0] == "GET")
    assert any(c[0] == "PATCH" and c[1] == "/api/v1/repos/cory/plan/pulls/9" for c in calls)


def test_forgejo_opens_a_pull_request_when_none_matches(forgejo_project):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"number": 5, "html_url": "https://forge.example.com/cory/plan/pulls/5"})

    made = pr.ensure_pull_request(forgejo_project, "main", ["a (Ada)"], client=_forgejo_client(handler))
    assert made == pr.PullRequest(5, "https://forge.example.com/cory/plan/pulls/5", True)
    post = next(c for c in calls if c[0] == "POST")
    assert post[1] == "/api/v1/repos/cory/plan/pulls" and post[2]["head"] == "planning" and post[2]["base"] == "main"


def test_pull_requests_are_only_for_repositories_on_the_configured_forge(forgejo, monkeypatch):
    monkeypatch.setenv("GIT_TOKEN", "t")
    mine = Registry([ProjectSpec(key="f", repo="https://forge.example.com/cory/plan.git", mode="branch")]).get("f")
    theirs = Registry([ProjectSpec(key="g", repo="https://github.com/o/r.git", mode="branch")]).get("g")
    assert pr.enabled(mine) and not pr.enabled(theirs)


def test_pull_request_client_carries_the_forge_token_scheme(forgejo):
    assert forgejo.client("tok").headers["Authorization"] == "token tok"
    assert get_forge({}).client("tok").headers["Authorization"] == "Bearer tok"


# ── webhooks ─────────────────────────────────────────────────────────────────

def test_forgejo_signature_headers(forgejo):
    body = b'{"x": 1}'
    hexsig = hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert forgejo.signature_ok("s", body, {"X-Forgejo-Signature": hexsig})
    assert forgejo.signature_ok("s", body, {"X-Gitea-Signature": hexsig})
    assert forgejo.signature_ok("s", body, {"X-Hub-Signature-256": "sha256=" + hexsig})
    assert not forgejo.signature_ok("s", body, {"X-Forgejo-Signature": hmac.new(b"t", body, hashlib.sha256).hexdigest()})
    assert not forgejo.signature_ok("s", body, {}) and not forgejo.signature_ok("", body, {"X-Forgejo-Signature": hexsig})


def test_github_accepts_only_its_own_header_and_pings():
    f = get_forge({})
    body = b"{}"
    hexsig = hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert f.signature_ok("s", body, {"X-Hub-Signature-256": "sha256=" + hexsig})
    assert not f.signature_ok("s", body, {"X-Forgejo-Signature": hexsig})
    assert f.is_ping({"X-GitHub-Event": "ping"}) and not f.is_ping({})


def test_webhook_route_accepts_a_forgejo_delivery(client, program, tmp_path, monkeypatch, forgejo):
    from app.config import _base
    from tests.test_poller import push_elsewhere
    monkeypatch.setattr(_base, "webhook_secret", "topsecret")
    poller.refresh_all(program)
    sha = push_elsewhere(program, tmp_path)
    body = json.dumps({"repository": {"full_name": "org/alpha", "clone_url": str(origin_of(program, "alpha"))}}).encode()
    good = hmac.new(b"topsecret", body, hashlib.sha256).hexdigest()
    assert client.post("/hooks/refresh", content=body, headers={"X-Forgejo-Signature": "0" * 64}).status_code == 401
    r = client.post("/hooks/refresh", content=body, headers={"X-Forgejo-Signature": good, "X-Forgejo-Event": "push"})
    assert r.status_code == 200 and r.json()["refreshed"] == ["alpha"]
    assert program.get("alpha").status.sha == sha
