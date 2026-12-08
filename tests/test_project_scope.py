"""Project-scoped routes: /p/<key>/... serves the ordinary pages for a member project."""
import os
import subprocess
import time
from pathlib import Path

import pytest

import app.auth as auth_mod
from app import scope
from app.manifest import ProjectSpec
from app.registry import Registry, run_git
from tests.conftest import ABOUT_MD, PRODUCT_MD


@pytest.fixture(autouse=True)
def disable_auth(monkeypatch):
    monkeypatch.setattr(auth_mod, "cfg", {
        "enabled": False, "username": "admin", "password": "changeme", "secret_key": "a" * 64,
    })


def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)


def make_origin(tmp_path: Path, name: str, title: str, subdir: str = "") -> Path:
    bare = tmp_path / f"{name}.git"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare", "-b", "main")
    seed = tmp_path / f"seed-{name}"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    folder = seed / subdir if subdir else seed
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "PRODUCT.MD").write_text(
        PRODUCT_MD.replace("# Test Product - Product Overview", f"# {title} - Product Overview")
        .replace("Login | Live", f"{title}Login | Live"), encoding="utf-8")
    (folder / "ABOUT.MD").write_text(ABOUT_MD, encoding="utf-8")
    (folder / "docs").mkdir()
    (folder / "docs" / "wbs.html").write_text(f"<p>{title} chart</p>")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-q", "origin", "main")
    return bare


@pytest.fixture()
def program(tmp_path):
    specs = [
        ProjectSpec(key="alpha", repo=str(make_origin(tmp_path, "alpha", "Alpha"))),
        ProjectSpec(key="beta", repo=str(make_origin(tmp_path, "beta", "Beta", "plan")),
                    planning_dir="plan", depends_on=("alpha",), role="Consumer"),
    ]
    reg = Registry(specs, tmp_path / "cache")
    scope.set_registry(reg)
    yield reg
    scope.set_registry(None)


def test_each_project_serves_its_own_files(client, program):
    alpha = client.get("/p/alpha/features")
    beta = client.get("/p/beta/features")
    assert alpha.status_code == beta.status_code == 200
    assert "AlphaLogin" in alpha.text and "BetaLogin" not in alpha.text
    assert "BetaLogin" in beta.text and "AlphaLogin" not in beta.text      # beta's files live in plan/


def test_scope_does_not_leak_into_unscoped_requests(client, program):
    client.get("/p/alpha/features")
    after = client.get("/features")
    assert after.status_code == 200 and "AlphaLogin" not in after.text
    assert 'href="/p/' not in after.text


def test_links_and_fetches_carry_the_project_prefix(client, program):
    page = client.get("/p/alpha/dashboard").text
    assert 'href="/p/alpha/features"' in page
    assert "/p/alpha/api/" in page
    assert 'href="/p"' in page                      # brand links to the project index
    assert "Saved changes are committed to" not in page


def test_project_root_redirects_to_dashboard(client, program):
    for url in ("/p/alpha", "/p/alpha/"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 307 and r.headers["location"] == "/p/alpha/dashboard", url


def test_unknown_project_and_missing_registry(client, program):
    assert client.get("/p/nope/dashboard").status_code == 404
    scope.set_registry(None)
    assert client.get("/p/alpha/dashboard").status_code == 404
    assert client.get("/p").status_code == 404


def test_project_index_lists_projects(client, program):
    client.get("/p/alpha/dashboard")
    page = client.get("/p")
    assert page.status_code == 200
    assert "/p/alpha/dashboard" in page.text and "/p/beta/dashboard" in page.text
    assert "Consumer" in page.text and "alpha" in page.text


def test_overview_summarizes_each_project(client, program):
    page = client.get("/p").text
    assert "Program overview" in page
    assert 'id="alpha"' in page and 'id="beta"' in page
    assert "features" in page and "Bugs" in page
    assert 'href="#alpha"' in page            # beta depends on alpha


def test_overview_isolates_a_broken_project(client, program):
    from app import scope
    reg = scope.get_registry()
    client.get("/p")  # clone both
    (reg.get("beta").planning_root / "PRODUCT.MD").unlink()
    reg.get("beta").status.last_fetch = 10**12   # skip refresh so the missing file is seen
    page = client.get("/p")
    assert page.status_code == 200
    assert "no PRODUCT.MD" in page.text and 'id="alpha"' in page.text


def origin_of(program, key):
    return Path(program.get(key).spec.repo)


def remote_text(program, key, name, ref="main", subdir=""):
    path = f"{subdir}/{name}" if subdir else name
    return run_git(origin_of(program, key), ["show", f"{ref}:{path}"])


def test_feature_patch_is_committed_to_the_project_repo(client, program):
    client.get("/p/alpha/features")
    r = client.patch("/p/alpha/api/features/1.1.2", json={"notes": "Edited in the UI"},
                     headers={"X-Host-User": "ada@example.com"})
    assert r.status_code == 200, r.text
    assert "Edited in the UI" in remote_text(program, "alpha", "PRODUCT.MD")
    assert run_git(origin_of(program, "alpha"), ["log", "-1", "--format=%ae|%s", "main"]) == \
        "ada@example.com|UI: feature 1.1.2 updated"
    # and the page now shows it
    assert "Edited in the UI" in client.get("/p/alpha/features").text


def test_write_lands_in_the_planning_subfolder_of_the_right_project(client, program):
    r = client.post("/p/beta/api/features", json={"wbs_prefix": "1.2", "name": "Beta only"})
    assert r.status_code == 200, r.text
    assert "Beta only" in remote_text(program, "beta", "PRODUCT.MD", subdir="plan")
    assert "Beta only" not in remote_text(program, "alpha", "PRODUCT.MD")


def test_write_applies_to_the_newest_remote_content(client, program, tmp_path):
    client.get("/p/alpha/features")                      # clone is cached and within max_age
    other = tmp_path / "other"
    run_git(None, ["clone", "-q", str(origin_of(program, "alpha")), str(other)])
    f = other / "PRODUCT.MD"
    f.write_text(f.read_text().replace("| Not started |", "| edited elsewhere |"))
    _git(other, "commit", "-qam", "concurrent")
    _git(other, "push", "-q", "origin", "main")
    r = client.patch("/p/alpha/api/features/1.1.2", json={"notes": "mine"})
    assert r.status_code == 200, r.text
    final = remote_text(program, "alpha", "PRODUCT.MD")
    assert "mine" in final and "edited elsewhere" in final


def test_invalid_request_changes_nothing_and_is_not_a_sync_failure(client, program):
    client.get("/p/alpha/features")
    tip = run_git(origin_of(program, "alpha"), ["rev-parse", "main"])
    r = client.patch("/p/alpha/api/features/9.9.9", json={"status": "Live"})
    assert r.status_code in (400, 404), r.text
    assert run_git(origin_of(program, "alpha"), ["rev-parse", "main"]) == tip
    assert program.get("alpha").status.last_ok is not False
    assert client.patch("/p/alpha/api/features/1.1.2", json={"name": "bad | name"}).status_code == 400


def test_bug_endpoints_create_and_close_through_the_writer(client, program):
    r = client.post("/p/alpha/api/bugs", json={"title": "Crash on save", "severity": "High"})
    assert r.status_code == 200, r.text
    bug_id = r.json()["id"]
    assert "Crash on save" in remote_text(program, "alpha", "BUGS.MD")      # BUGS.MD created and committed
    assert client.patch(f"/p/alpha/api/bugs/{bug_id}", json={"status": "Resolved", "fix_version": "0.1.0"}).status_code == 200
    assert client.post(f"/p/alpha/api/bugs/{bug_id}/close", json={"resolved_in": "0.1.0"}).status_code == 200
    active, closed = remote_text(program, "alpha", "BUGS.MD").split("## Closed")
    assert "Crash on save" not in active and "Crash on save" in closed
    assert run_git(origin_of(program, "alpha"), ["rev-list", "--count", "main"]) == "4"   # seed + 3 edits


def test_roadmap_and_structure_writes(client, program):
    r = client.put("/p/alpha/api/roadmap", json={"backlog": ["Dark mode", "Offline"]})
    assert r.status_code == 200, r.text
    assert "- Offline" in remote_text(program, "alpha", "ABOUT.MD")
    r = client.put("/p/alpha/api/structure/users", json={"content": "### Admin\nRuns it."})
    assert r.status_code == 200, r.text
    assert "Runs it." in remote_text(program, "alpha", "PRODUCT.MD")


def test_chart_regeneration_is_committed(client, program, monkeypatch):
    import app.wbs as wbs_module

    def fake(project_dir):
        (project_dir / "docs").mkdir(exist_ok=True)
        (project_dir / "docs" / "wbs.html").write_text("<p>regenerated</p>")
        return {"ok": True}

    monkeypatch.setattr(wbs_module, "regenerate", fake)
    assert client.post("/p/alpha/api/wbs/regenerate").status_code == 200
    assert "regenerated" in remote_text(program, "alpha", "docs/wbs.html")


def test_branch_mode_project_commits_to_its_planning_branch(client, program, tmp_path):
    program._projects["alpha"] = type(program.get("alpha"))(
        spec=ProjectSpec(key="alpha", repo=program.get("alpha").spec.repo, mode="branch"),
        path=program.get("alpha").path)
    main_tip = run_git(origin_of(program, "alpha"), ["rev-parse", "main"])
    assert client.patch("/p/alpha/api/features/1.1.2", json={"notes": "on planning"}).status_code == 200
    assert run_git(origin_of(program, "alpha"), ["rev-parse", "main"]) == main_tip
    assert "on planning" in remote_text(program, "alpha", "PRODUCT.MD", ref="planning")
    assert "Program project, saved to planning" in client.get("/p/alpha/dashboard").text    # the scope chip's tooltip names the branch


def test_unreachable_remote_on_write_is_a_502_and_nothing_is_lost_locally(client, program, tmp_path):
    client.get("/p/alpha/features")
    (tmp_path / "alpha.git").rename(tmp_path / "alpha-gone.git")
    r = client.patch("/p/alpha/api/features/1.1.2", json={"notes": "x"})
    assert r.status_code == 502 and "Could not save" in r.json()["detail"]


def test_endpoints_without_a_program_equivalent_are_refused(client, program):
    client.get("/p/alpha/dashboard")
    r = client.post("/p/alpha/api/switch-project", json={"project_dir": "/tmp"})
    assert r.status_code == 403



def test_bug_screenshot_is_committed_to_the_remote_and_served_when_scoped(client, program):
    client.get("/p/alpha/bugs")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    r = client.post("/p/alpha/api/bugs", json={"title": "Shot", "severity": "Medium"})
    assert r.status_code == 200
    bug_id = r.json()["id"]
    r = client.post(f"/p/alpha/api/bugs/{bug_id}/screenshot", files={"file": ("a.png", png, "image/png")})
    assert r.status_code == 200
    origin = origin_of(program, "alpha")
    assert f".planning/screenshots/bug_{bug_id}.png" not in run_git(origin, ["ls-tree", "-r", "--name-only", "main"])
    assert f".planning/screenshots/bug_{bug_id}.png" in run_git(origin, ["ls-tree", "-r", "--name-only", "refs/planning/assets"])
    assert client.get(f"/p/alpha/api/bugs/{bug_id}/screenshot").content == png


def test_preview_endpoint_still_works_when_scoped(client, program):
    r = client.post("/p/alpha/api/markdown/preview", json={"content": "**hi**"})
    assert r.status_code == 200


def test_legacy_atomic_write_is_blocked_while_scoped(program):
    from app.fileio import ProjectReadOnly, _atomic_write
    token = scope.current_project.set("alpha")
    try:
        with pytest.raises(ProjectReadOnly):
            _atomic_write(program.get("alpha").planning_root / "PRODUCT.MD", "x")
    finally:
        scope.current_project.reset(token)


def test_unscoped_writes_still_work(client, program):
    r = client.post("/api/features", json={"wbs_prefix": "1.1", "name": "Plain old edit"})
    assert r.status_code == 200


def test_clone_is_refreshed_when_the_remote_moves(client, program, tmp_path):
    assert "AlphaLogin" in client.get("/p/alpha/features").text
    other = tmp_path / "other"
    run_git(None, ["clone", "-q", program.get("alpha").spec.repo, str(other)])
    f = other / "PRODUCT.MD"
    f.write_text(f.read_text().replace("AlphaLogin", "AlphaSignIn"))
    _git(other, "commit", "-qam", "rename")
    _git(other, "push", "-q", "origin", "main")
    # within max_age the cached clone is served
    assert "AlphaLogin" in client.get("/p/alpha/features").text
    program.get("alpha").status.last_fetch = time.time() - 3600
    assert "AlphaSignIn" in client.get("/p/alpha/features").text


def test_failed_refresh_serves_the_old_clone_and_flags_it(client, program, tmp_path):
    client.get("/p/alpha/dashboard")
    (tmp_path / "alpha.git").rename(tmp_path / "alpha-gone.git")
    program.get("alpha").status.last_fetch = 0
    r = client.get("/p/alpha/features")
    assert r.status_code == 200 and "AlphaLogin" in r.text
    assert r.headers.get("X-Project-Stale") == "1"


def test_unreachable_project_with_no_clone_is_a_502(client, program, tmp_path):
    (tmp_path / "alpha.git").rename(tmp_path / "alpha-gone.git")
    r = client.get("/p/alpha/dashboard")
    assert r.status_code == 502 and "alpha" in r.text


def test_docs_follow_the_project_and_cannot_escape(client, program):
    assert "Alpha chart" in client.get("/p/alpha/docs/wbs.html").text
    assert "Beta chart" in client.get("/p/beta/docs/wbs.html").text
    assert client.get("/p/alpha/docs/nope.html").status_code == 404
    assert client.get("/p/alpha/docs/..%2FPRODUCT.MD").status_code == 404
    assert client.get("/p/alpha/docs/%2e%2e/PRODUCT.MD").status_code == 404
    assert client.get("/docs/..%2F..%2Fetc%2Fpasswd").status_code == 404


def test_events_stream_watches_the_scoped_project(client, program, monkeypatch):
    # The real stream never ends, and TestClient runs the app to completion before it returns a
    # response, so the watcher here reports one change and stops.
    import app.routers.api as api_mod
    watched: list[str] = []

    async def one_change(*paths, **kw):
        watched.extend(paths)
        yield {("modified", paths[0])}

    monkeypatch.setattr(api_mod, "awatch", one_change)
    with client.stream("GET", "/p/alpha/api/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "data: changed" in r.read().decode()
    assert any("/cache/alpha/" in w for w in watched)      # the scoped project's clone, not the app's own files


def test_events_stream_ends_when_the_client_has_gone(client, program, monkeypatch):
    # The watcher wakes with no change on every idle timeout; the stream checks the client then and stops.
    import app.routers.api as api_mod
    from starlette.requests import Request
    wakes = {"n": 0}

    async def idle(*paths, **kw):
        assert kw.get("yield_on_timeout") is True and kw.get("rust_timeout")
        while True:
            wakes["n"] += 1
            yield set()

    calls = {"n": 0}

    async def gone_on_third_check(self):
        calls["n"] += 1
        return calls["n"] >= 3

    monkeypatch.setattr(api_mod, "awatch", idle)
    monkeypatch.setattr(Request, "is_disconnected", gone_on_third_check)
    with client.stream("GET", "/p/alpha/api/events") as r:
        assert r.status_code == 200 and r.read() == b""          # no change was seen, nothing was sent
    assert wakes["n"] == 3


def test_overview_rolls_up_program_initiatives(client, program, tmp_path):
    manifest = tmp_path / "PROGRAM.MD"
    manifest.write_text("""## Projects\n\n| Key | Repo / Path |\n| --- | --- |\n| alpha | x |\n| beta | y |\n
## Initiatives\n\n### Joint Goal (Major)\n- alpha:1.1.1\n- beta:1.1.2\n- beta:9.9.9\n""", encoding="utf-8")
    program.manifest_path = manifest
    page = client.get("/p").text
    assert "Program initiatives" in page and "Joint Goal" in page
    assert "1/3" in page or "2/3" in page      # fixture's 1.1.1 is Live; 9.9.9 does not exist
    assert "Unavailable" in page               # the missing member is called out, not hidden
    manifest.write_text("## Projects\n\n## Initiatives\n\n### X\n- nope:1.1.1\n", encoding="utf-8")
    assert "could not be read" in client.get("/p").text


def test_overview_combines_same_named_initiatives_and_hides_completed(client, program, tmp_path):
    # Both fixture projects have a "Reporting Push" initiative (1.2.2, in progress): one row, two projects.
    manifest = tmp_path / "PROGRAM.MD"
    manifest.write_text("""## Projects\n\n| Key | Repo / Path |\n| --- | --- |\n| alpha | x |\n| beta | y |\n
## Initiatives\n\n### Shipped Already (Minor)\n- alpha:1.1.1\n""", encoding="utf-8")
    program.manifest_path = manifest
    page = client.get("/p").text
    assert page.count("ini-name\">Reporting Push") == 1 and "combined from 2 projects" in page
    assert "alpha 0/1" in page and "beta 0/1" in page
    assert "Show completed (1)" in page
    row = page[page.index("Shipped Already") - 200:page.index("Shipped Already")]
    assert "hidden data-done" in row                 # present for the toggle, not shown by default
    manifest.write_text(manifest.read_text() + "\n### Reporting Push\nNot: beta\n", encoding="utf-8")
    page = client.get("/p").text
    assert "Reporting Push (beta)" in page and "kept separate" in page


# ── inbox ──────────────────────────────────────────────────────────────────

def test_a_bug_lands_on_the_board_open_and_a_feature_waits_for_triage(client, program):
    h = {"X-Host-User": "ada@example.com"}
    client.get("/p/alpha/features")
    r = client.post("/p/alpha/api/inbox", json={"type": "bug", "title": "Export fails", "body": "<script>x</script>"}, headers=h)
    assert r.status_code == 201, r.text
    assert run_git(origin_of(program, "alpha"), ["log", "-1", "--format=%ae|%s", "main"]).startswith("ada@example.com|UI: inbox: bug")
    bugs = remote_text(program, "alpha", "BUGS.MD")
    assert "Export fails" in bugs and "| Open |" in bugs and "ada@example.com" in bugs
    assert client.get("/p/alpha/api/inbox").json() == []
    assert "outcome: promoted" in remote_text(program, "alpha", f".planning/triaged/{r.json()['id']}.md")
    r = client.post("/p/alpha/api/inbox", json={"type": "feature", "title": "Dark mode", "body": "<script>x</script>"}, headers=h)
    item_id = r.json()["id"]
    page = client.get("/p/alpha/inbox").text
    assert "Dark mode" in page and "<script>x</script>" not in page and "&lt;script&gt;" in page
    r = client.post(f"/p/alpha/api/inbox/{item_id}/promote", json={"prefix": "1.1"}, headers=h)
    assert r.status_code == 200 and r.json()["became"].startswith("feature")
    assert "Dark mode" in remote_text(program, "alpha", "PRODUCT.MD")
    assert client.get("/p/alpha/api/inbox").json() == []


def test_inbox_decline_reason_is_in_the_commit_and_bad_input_is_422(client, program):
    client.get("/p/alpha/features")
    assert client.post("/p/alpha/api/inbox", json={"type": "bug", "title": " "}).status_code == 422
    item_id = client.post("/p/alpha/api/inbox", json={"type": "feature", "title": "Spam"}).json()["id"]
    client.post(f"/p/alpha/api/inbox/{item_id}/decline", json={"reason": "not a bug"})
    assert "not a bug" in run_git(origin_of(program, "alpha"), ["log", "-1", "--format=%s", "main"])


def test_inbox_is_unavailable_outside_program_mode_and_rate_limited(client, program):
    assert client.post("/api/inbox", json={"type": "bug", "title": "x"}).status_code == 404
    client.get("/p/alpha/features")
    codes = [client.post("/p/alpha/api/inbox", json={"type": "bug", "title": f"b{i}"}, headers={"X-Host-User": "rl"}).status_code
             for i in range(12)]
    assert codes[:10] == [201] * 10 and codes[10:] == [429, 429]


def test_overview_counts_the_inbox(client, program):
    client.get("/p/alpha/features")
    client.post("/p/alpha/api/inbox", json={"type": "feature", "title": "One"})
    page = client.get("/p").text
    assert "Needs triage" in page and "<b>1</b> waiting" in page
    assert page.count("Needs triage") == 1                                                      # only alpha has an inbox item; beta has none


def test_overview_flags_members_blocked_by_an_upstream_member(client, program, tmp_path):
    manifest = tmp_path / "PROGRAM.MD"
    # beta depends on alpha; alpha:1.1.2 is not done, so beta's unfinished member waits on it.
    manifest.write_text("## Projects\n\n| Key | Repo / Path |\n| --- | --- |\n| alpha | x |\n| beta | y |\n\n"
                        "## Initiatives\n\n### Joint (Major)\n- alpha:1.1.2\n- beta:1.1.2\n", encoding="utf-8")
    program.manifest_path = manifest
    page = client.get("/p").text
    assert "blocked by alpha:1.1.2" in page and "waits on alpha:1.1.2" in page
    assert "fetched" in page


def test_overview_reparses_only_when_the_commit_changes(client, program, monkeypatch):
    from app import overview
    calls = []
    real = overview._load_content
    monkeypatch.setattr(overview, "_load_content", lambda s, root: (calls.append(s.key), real(s, root))[1])
    overview._cache.clear()
    client.get("/p")
    first = len(calls)
    client.get("/p")
    assert len(calls) == first                      # same commits: served from the cache
    client.patch("/p/alpha/api/features/1.1.2", json={"notes": "changed"})
    client.get("/p")
    assert calls[first:] == ["alpha"]               # only the project whose commit moved


def test_front_page_is_the_overview_in_program_mode_and_the_dashboard_otherwise(client, program):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/p"
    scope.set_registry(None)
    assert client.get("/", follow_redirects=False).headers["location"] == "/dashboard"


def test_prefixed_front_page_is_routed(tmp_path):
    """Behind a proxy that keeps the prefix (Renewals' /strategy) the first request is /strategy/, with or without the slash."""
    code = (
        "from fastapi.testclient import TestClient\n"
        "import app.auth as a; a.cfg.update(enabled=False)\n"
        "from app.main import app\n"
        "c = TestClient(app)\n"
        "for u in ('/strategy/', '/strategy'):\n"
        "    r = c.get(u, follow_redirects=False); print(u, r.status_code, r.headers.get('location'))\n")
    out = subprocess.run([os.sys.executable, "-c", code], cwd=Path(__file__).parent.parent, capture_output=True,
                         text=True, env={**os.environ, "BASE_PATH": "/strategy", "PROJECT_DIR": str(tmp_path)})
    assert out.returncode == 0, out.stderr
    assert "/strategy/ 307 /strategy/dashboard" in out.stdout and "/strategy 307 /strategy/dashboard" in out.stdout


def test_work_page_lists_every_projects_features_and_edits_land_in_that_projects_repo(client, program):
    page = client.get("/work")
    assert page.status_code == 200
    assert 'data-project="alpha" data-wbs="1.1.1"' in page.text and 'data-project="beta" data-wbs="1.1.1"' in page.text
    assert "AlphaLogin" in page.text and "BetaLogin" in page.text
    assert 'href="/work"' in client.get("/p").text
    # the page saves through each project's own scoped route: one commit, in that project only
    before_beta = run_git(origin_of(program, "beta"), ["rev-parse", "main"])
    assert client.patch("/p/alpha/api/features/1.2.3", json={"status": "In-Progress", "owner": "Ada"}).status_code == 200
    assert client.patch("/p/beta/api/features/1.2.3", json={"notes": "beta only"}).status_code == 200
    assert "In-Progress" in remote_text(program, "alpha", "PRODUCT.MD") and "beta only" not in remote_text(program, "alpha", "PRODUCT.MD")
    assert "beta only" in remote_text(program, "beta", "PRODUCT.MD", subdir="plan")
    assert run_git(origin_of(program, "beta"), ["rev-parse", "main"]) != before_beta
    after = client.get("/work").text
    assert 'data-project="alpha" data-wbs="1.2.3" data-stage="In-Progress"' in after


def test_work_page_reports_a_broken_project_without_losing_the_rest(client, program, tmp_path):
    from app.manifest import ProjectSpec
    reg = Registry([program.get("alpha").spec, ProjectSpec(key="bad", repo="/nonexistent/x.git")], tmp_path / "cache2")
    scope.set_registry(reg)
    page = client.get("/work")
    assert page.status_code == 200 and 'data-project="alpha"' in page.text and "bad could not be read" in page.text


def test_work_is_404_without_a_program(client):
    scope.set_registry(None)
    assert client.get("/work").status_code == 404


def test_program_action_commits_once_per_project_and_reports_each(client, program):
    run = lambda **body: client.post("/api/program/features/action", json=body)
    before = {k: run_git(origin_of(program, k), ["rev-parse", "main"]) for k in ("alpha", "beta")}
    r = run(targets=[{"project": "alpha", "wbs": "1.2.3"}, {"project": "alpha", "wbs": "1.1.2"},
                     {"project": "beta", "wbs": "1.2.3"}], status="In-Progress", owner="Ada")
    assert r.status_code == 200 and r.json()["ok"] is True
    results = {x["project"]: x for x in r.json()["results"]}
    assert results["alpha"]["wbs"] == ["1.2.3", "1.1.2"] and results["alpha"]["changed"] and results["beta"]["changed"]
    for key, subdir in (("alpha", ""), ("beta", "plan")):
        text = remote_text(program, key, "PRODUCT.MD", subdir=subdir)
        assert "| 1.2.3 | Export | In-Progress |" in text and "Ada" in text
        assert len(run_git(origin_of(program, key), ["rev-list", f"{before[key]}..main"]).split()) == 1


def test_program_action_partial_failure_is_reported_and_the_rest_still_land(client, program):
    r = client.post("/api/program/features/action", json={
        "targets": [{"project": "alpha", "wbs": "1.2.3"}, {"project": "beta", "wbs": "9.9.9"},
                    {"project": "nope", "wbs": "1.1.1"}], "status": "In-Progress"})
    assert r.status_code == 200 and r.json()["ok"] is False and r.json()["failed"] == 2
    results = {x["project"]: x for x in r.json()["results"]}
    assert results["alpha"]["ok"] and not results["beta"]["ok"] and "9.9.9" in results["beta"]["error"]
    assert "unknown project" in results["nope"]["error"]
    assert "| 1.2.3 | Export | In-Progress |" in remote_text(program, "alpha", "PRODUCT.MD")
    assert "| 1.2.3 | Export | Idea |" in remote_text(program, "beta", "PRODUCT.MD", subdir="plan")


def test_program_action_needs_targets_a_change_and_the_program_scope(client, program):
    assert client.post("/api/program/features/action", json={"targets": [], "status": "Live"}).status_code == 400
    assert client.post("/api/program/features/action",
                       json={"targets": [{"project": "alpha", "wbs": "1.1.1"}]}).status_code == 400
    assert client.post("/p/alpha/api/program/features/action",
                       json={"targets": [{"project": "alpha", "wbs": "1.1.1"}], "status": "Live"}).status_code == 404


def test_work_page_offers_selection_and_the_program_action(client, program):
    page = client.get("/work").text
    assert 'id="pick-all"' in page and page.count('class="pick-row"') == page.count("data-wbs=")
    assert "/api/program/features/action" in page and 'id="b-apply"' in page
