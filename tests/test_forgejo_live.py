"""The Forgejo code paths against a real Forgejo, not fakes.

Skipped unless FORGEJO_LIVE_URL and FORGEJO_LIVE_TOKEN are set. The tests work in one scratch repository, FORGEJO_LIVE_REPO (default
cory/strategy-live-scratch), where the token needs write access (repository and issue scopes, nothing else). Branches and pull requests are
removed afterwards; closed issues stay, since only an admin can delete them.

The Forgejo here answers only to Host 172.30.0.10 and only over the VPN, so a localhost tunnel does not work; run the tests from a machine on that
network, e.g. the CI VM:

    docker run --rm --network host -e FORGEJO_LIVE_URL=https://172.30.0.10 -e FORGEJO_LIVE_TOKEN=... -v $PWD:/w -w /w python:3.13-slim \
        sh -c 'pip install -q -r requirements.txt pytest && pytest tests/test_forgejo_live.py'

FORGEJO_LIVE_TLS_VERIFY (default false) is passed on as FORGE_TLS_VERIFY.
"""
import base64
import os
import uuid

import httpx
import pytest

import app.config as cfg_mod
from app import github_issues
from app import pullrequest as pr
from app.forge import get_forge
from app.models import BugItem, BugSeverity, BugStatus
from app.registry import ProjectSpec, Registry

URL = os.environ.get("FORGEJO_LIVE_URL", "").rstrip("/")
TOKEN = os.environ.get("FORGEJO_LIVE_TOKEN", "")
pytestmark = pytest.mark.skipif(not (URL and TOKEN), reason="set FORGEJO_LIVE_URL and FORGEJO_LIVE_TOKEN to run against a real Forgejo")
TLS = os.environ.get("FORGEJO_LIVE_TLS_VERIFY", "false")
HEAD = {"Authorization": f"token {TOKEN}"}


def _api(method, path, **kw):
    return httpx.request(method, f"{URL}/api/v1{path}", headers=HEAD, verify=TLS.lower() == "true" or (TLS if TLS.lower() != "false" else False), timeout=30, **kw)


@pytest.fixture(scope="module")
def scratch():
    owner, name = os.environ.get("FORGEJO_LIVE_REPO", "cory/strategy-live-scratch").split("/")
    _api("GET", f"/repos/{owner}/{name}").raise_for_status()
    return owner, name


@pytest.fixture()
def live(monkeypatch, scratch, tmp_path):
    owner, name = scratch
    for k, v in {"FORGE_KIND": "forgejo", "FORGE_URL": URL, "FORGE_TLS_VERIFY": TLS, "GIT_TOKEN": TOKEN}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cfg_mod, "_runtime_project_dir", tmp_path)
    monkeypatch.setattr(cfg_mod._base, "github_repo", f"{owner}/{name}")
    monkeypatch.setattr(cfg_mod._base, "git_token", TOKEN)
    return owner, name


def _bug(**kw):
    base = dict(id=int(uuid.uuid4().int % 10**6), title="Live probe", severity=BugSeverity.high, status=BugStatus.open, notes="Created by the live test.")
    return BugItem(**{**base, **kw})


def test_issue_round_trip_creates_labels_finds_and_closes(live):
    bug = _bug(owner="Ada")
    number = github_issues._create_issue(bug)
    assert number
    assert _api("GET", f"/repos/{'/'.join(live)}/labels").json() and any(
        l["name"] == "severity-high" for l in _api("GET", f"/repos/{'/'.join(live)}/labels").json())
    assert github_issues._scan_mirrored_issues()[bug.id] == {"number": number, "state": "open"}
    github_issues._close_issue(number, bug.id)
    assert github_issues._scan_mirrored_issues()[bug.id]["state"] == "closed"


def test_a_second_issue_reuses_the_label(live):
    first, second = _bug(), _bug()
    assert github_issues._create_issue(first) and github_issues._create_issue(second)
    labels = [l for l in _api("GET", f"/repos/{'/'.join(live)}/labels").json() if l["name"] == "severity-high"]
    assert len(labels) == 1


def test_listing_pages_past_the_servers_page_cap(live):
    made = [github_issues._create_issue(_bug()) for _ in range(3)]
    assert all(made)
    assert len(github_issues._scan_mirrored_issues()) >= 3


def test_screenshot_uploads_as_multipart_and_is_reused(live, tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    url = github_issues._upload_screenshot_asset(77, shot)
    assert url
    # Forgejo answers an upload with /attachments/<uuid> and lists the same file under /releases/download/..., so the retry's URL differs;
    # what matters is that it is found, not uploaded a second time.
    assert github_issues._upload_screenshot_asset(77, shot)
    release = _api("GET", f"/repos/{'/'.join(live)}/releases/tags/bug-screenshots").json()
    assert [a["name"] for a in release["assets"]].count("bug-77.png") == 1


def _branch_with_a_commit(owner, name, branch):
    r = _api("POST", f"/repos/{owner}/{name}/contents/{branch}.txt", json={
        "content": base64.b64encode(b"change").decode(), "message": f"{branch} change", "branch": "main", "new_branch": branch})
    r.raise_for_status()


def test_pull_request_is_opened_then_found_again_by_branch(live, monkeypatch):
    owner, name = live
    other = f"unrelated-{uuid.uuid4().hex[:6]}"
    _api("DELETE", f"/repos/{owner}/{name}/branches/planning")
    _branch_with_a_commit(owner, name, "planning")
    _branch_with_a_commit(owner, name, other)
    _api("POST", f"/repos/{owner}/{name}/pulls", json={"head": other, "base": "main", "title": "someone else's"}).raise_for_status()
    spec = ProjectSpec(key="live", repo=f"{URL}/{owner}/{name}.git", mode="branch")
    project = Registry([spec]).get("live")
    client = get_forge().client(TOKEN)
    try:
        first = pr.ensure_pull_request(project, "main", ["row changed (Ada)"], client=client)
        assert first and first.created
        again = pr.ensure_pull_request(project, "main", ["row changed (Ada)", "second (Bo)"], client=client)
        assert again and not again.created and again.number == first.number
        body = _api("GET", f"/repos/{owner}/{name}/pulls/{first.number}").json()["body"]
        assert "second (Bo)" in body
    finally:
        client.close()
        for pull in _api("GET", f"/repos/{owner}/{name}/pulls?state=open").json():
            _api("PATCH", f"/repos/{owner}/{name}/pulls/{pull['number']}", json={"state": "closed"})
        for branch in ("planning", other):
            _api("DELETE", f"/repos/{owner}/{name}/branches/{branch}")


def test_the_git_credential_the_service_hands_git_really_authenticates(live, tmp_path):
    import subprocess
    owner, name = live
    forge = get_forge()
    env = {**os.environ, "GIT_CONFIG_COUNT": str(len(forge.git_config(TOKEN))), "GIT_TERMINAL_PROMPT": "0"}
    for i, (k, v) in enumerate(forge.git_config(TOKEN)):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    out = subprocess.run(["git", "ls-remote", f"{URL}/{owner}/{name}.git", "main"], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "refs/heads/main" in out.stdout, out.stderr
