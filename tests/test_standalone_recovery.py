"""A project edited in standalone mode (files changed on its default branch, outside the
`strategy` CLI) must find its way back into the program: the planning branch merges those
edits, ABOUT.MD lists combine, and a merge that still conflicts can be unblocked."""
import pytest

from app.cli import _is_repo, main
from app.mergedriver import merge_text
from app.registry import RegistryError, SyncConflict, run_git
from app.sync_resolve import keep_planning
from app.writer import Actor, edit_file
from tests.test_registry_writer import _git, clone_of, live, make_registry, origin, remote_file  # noqa: F401

ABOUT = """\
# Changelog

## 0.1.0
- first release

# Roadmap

## Initiatives

### Auth Push (Major)
- 1.1.1
- 1.1.2

## Backlog
- Mobile
- Offline
"""


# ── ABOUT.MD merges ─────────────────────────────────────────────────────────

def test_about_items_added_on_both_sides_are_all_kept():
    ours = ABOUT.replace("- 1.1.2\n", "- 1.1.2\n- 1.2.1\n")
    theirs = ABOUT.replace("- 1.1.2\n", "- 1.1.2\n- 1.3.1\n")
    merged = merge_text(ABOUT, ours, theirs, "about")
    assert "- 1.2.1\n- 1.3.1\n" in merged


def test_about_item_deleted_on_one_side_stays_deleted_while_the_other_side_adds():
    ours = ABOUT.replace("- Mobile\n- Offline\n", "- Offline\n- Sync\n")
    theirs = ABOUT.replace("- Mobile\n- Offline\n", "- Mobile\n- Search\n")
    merged = merge_text(ABOUT, ours, theirs, "about")
    backlog = merged.split("## Backlog")[1]
    assert "Sync" in backlog and "Search" in backlog
    assert "Mobile" not in backlog and "Offline" not in backlog


def test_about_entries_both_sides_inserted_at_the_same_spot_are_both_kept():
    ours = ABOUT.replace("# Changelog\n\n", "# Changelog\n\n## 0.1.1\n- fix A\n\n")
    theirs = ABOUT.replace("# Changelog\n\n", "# Changelog\n\n## 0.2.0\n- feature B\n\n")
    merged = merge_text(ABOUT, ours, theirs, "about")
    assert "## 0.1.1" in merged and "## 0.2.0" in merged and "## 0.1.0" in merged


def test_about_prose_changed_on_both_sides_conflicts_unless_asked_to_keep_ours():
    ours = ABOUT.replace("- first release", "First release, planning wording")
    theirs = ABOUT.replace("- first release", "First release, main wording")
    assert merge_text(ABOUT, ours, theirs, "about") is None
    dropped: list[str] = []
    merged = merge_text(ABOUT, ours, theirs, "about", dropped=dropped)
    assert "planning wording" in merged and "main wording" not in merged
    assert dropped == ["First release, main wording"]


def test_keeping_ours_in_a_table_file_loses_prose_but_never_a_row():
    base = remote_text = "# Demo\n\n| WBS | Feature | Status |\n| --- | --- | --- |\n| 1.1.1 | Login | Idea |\n"
    ours = base.replace("# Demo", "# Planning title")
    theirs = base.replace("# Demo", "# Main title").replace("| 1.1.1 | Login | Idea |",
                                                            "| 1.1.1 | Login | Live |")
    assert merge_text(base, ours, theirs, "product") is None
    dropped: list[str] = []
    merged = merge_text(remote_text, ours, theirs, "product", dropped=dropped)
    assert "# Planning title" in merged and "| 1.1.1 | Login | Live |" in merged
    assert dropped == ["# Main title"]


# ── The planning branch takes standalone edits ──────────────────────────────

def _main_edit(tmp_path, origin, name, change, msg="standalone edit"):  # noqa: F811
    other = clone_of(tmp_path, origin, f"dev-{msg.replace(' ', '-')}")
    f = other / name
    f.write_text(change(f.read_text() if f.exists() else ""))
    _git(other, "add", "-A")
    _git(other, "commit", "-qm", msg)
    _git(other, "push", "-q", "origin", "main")


def test_about_edits_on_main_merge_into_the_planning_branch(tmp_path, origin):  # noqa: F811
    _main_edit(tmp_path, origin, "ABOUT.MD", lambda _: ABOUT, "add about")
    reg = make_registry(tmp_path, origin, mode="branch")
    edit_file(reg, "demo", "ABOUT.MD", lambda t: t.replace("- 1.1.2\n", "- 1.1.2\n- 1.2.1\n"), "planning adds")
    _main_edit(tmp_path, origin, "ABOUT.MD", lambda t: t.replace("- 1.1.2\n", "- 1.1.2\n- 1.3.1\n"), "main adds")
    edit_file(reg, "demo", "PRODUCT.MD", live("1.1.1"), "next write")
    about = remote_file(origin, "planning", "ABOUT.MD")
    assert "- 1.2.1" in about and "- 1.3.1" in about


def _conflicted(tmp_path, origin):  # noqa: F811
    """A branch-mode project whose title was changed on both branches, and a row added on main."""
    reg = make_registry(tmp_path, origin, mode="branch")
    edit_file(reg, "demo", "PRODUCT.MD", lambda t: t.replace("# Demo", "# Planning title"), "planning title")
    _main_edit(tmp_path, origin, "PRODUCT.MD",
               lambda t: t.replace("# Demo", "# Main title") + "| 1.1.3 | Reset | Idea | 3 | 1 | from main |\n",
               "main title")
    return reg


def test_a_conflict_names_its_files_and_blocks_writes(tmp_path, origin):  # noqa: F811
    reg = _conflicted(tmp_path, origin)
    with pytest.raises(SyncConflict) as info:
        edit_file(reg, "demo", "PRODUCT.MD", live("1.1.2"), "blocked")
    assert info.value.files == ["PRODUCT.MD"]
    assert reg.get("demo").status.conflict_files == ["PRODUCT.MD"]


def test_keep_planning_unblocks_the_project_and_lists_what_it_left_out(tmp_path, origin):  # noqa: F811
    reg = _conflicted(tmp_path, origin)
    with pytest.raises(SyncConflict):
        reg.refresh("demo")
    result = keep_planning(reg, "demo", Actor("Ada", "ada@example.com"))
    assert result.merged and result.files == ["PRODUCT.MD"]
    assert result.dropped == {"PRODUCT.MD": ["# Main title"]}
    assert reg.get("demo").status.conflict_files == []
    planning = remote_file(origin, "planning")
    assert "# Planning title" in planning and "| 1.1.3 | Reset |" in planning
    log = run_git(origin, ["log", "-1", "--format=%an|%B", "planning"])
    assert log.startswith("Ada|Merge main into planning") and "# Main title" in log
    edit_file(reg, "demo", "PRODUCT.MD", live("1.1.2"), "unblocked")
    assert "| 1.1.2 | Logout | Live |" in remote_file(origin, "planning")


def test_keep_planning_with_nothing_to_resolve_changes_nothing(tmp_path, origin):  # noqa: F811
    reg = make_registry(tmp_path, origin, mode="branch")
    edit_file(reg, "demo", "PRODUCT.MD", live("1.1.1"), "planning")
    tip = run_git(origin, ["rev-parse", "planning"])
    assert keep_planning(reg, "demo").merged is False
    assert run_git(origin, ["rev-parse", "planning"]) == tip


def test_keep_planning_needs_a_planning_branch(tmp_path, origin):  # noqa: F811
    with pytest.raises(RegistryError, match="no planning branch"):
        keep_planning(make_registry(tmp_path, origin), "demo")


# ── The CLI: a manifest named by repository, standalone without one ─────────

@pytest.fixture()
def program_repo(tmp_path, origin, monkeypatch):  # noqa: F811
    bare = tmp_path / "program.git"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare", "-b", "main")
    seed = tmp_path / "program-seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "PROGRAM.MD").write_text(
        "## Projects\n\n| Key | Repo / Path | Mode |\n| --- | --- | --- |\n"
        f"| demo | {origin} | branch |\n| spare | {origin} | direct |\n", encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "program")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-q", "origin", "main")
    monkeypatch.setenv("STRATEGY_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("STRATEGY_ACTOR", "Grace Hopper <grace@example.com>")
    monkeypatch.delenv("STRATEGY_MANIFEST", raising=False)
    return f"file://{bare}"


def test_manifest_can_be_a_repository_url(program_repo, origin, capsys):  # noqa: F811
    assert main(["--manifest", program_repo, "-p", "demo", "feature", "status", "1.1.1", "live"]) == 0
    assert "| 1.1.1 | Login | Live |" in remote_file(origin, "planning")


def test_sync_resolve_from_the_cli(program_repo, tmp_path, origin, capsys):  # noqa: F811
    assert main(["--manifest", program_repo, "-p", "demo", "feature", "notes", "1.1.1", "planning note"]) == 0
    _main_edit(tmp_path, origin, "PRODUCT.MD", lambda t: t.replace("# Demo", "# Main title"), "main title")
    assert main(["--manifest", program_repo, "-p", "demo", "feature", "status", "1.1.2", "live"]) == 0  # rows merge
    capsys.readouterr()
    assert main(["--manifest", program_repo, "-p", "demo", "sync", "resolve"]) == 0
    assert "nothing to resolve" in capsys.readouterr().out


def test_without_a_manifest_the_cli_says_the_repository_is_standalone(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("STRATEGY_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    assert main(["bug", "status", "1", "resolved"]) != 0
    assert "standalone" in capsys.readouterr().err


@pytest.mark.parametrize("value,expected", [
    ("https://forge.example/acme/program.git", True),
    ("git@forge.example:acme/program.git", True),
    ("forge:acme/program.git", True),
    ("/tmp/program/PROGRAM.MD", False),
    ("program/PROGRAM.MD", False),
    ("C:\\program\\PROGRAM.MD", False),
])
def test_what_counts_as_a_manifest_repository(value, expected):
    assert _is_repo(value) is expected


# ── The program overview shows a stuck project and unblocks it ──────────────

def test_overview_shows_a_conflict_and_the_endpoint_resolves_it(client, tmp_path, monkeypatch):
    import app.auth as auth_mod
    from app import scope
    from app.manifest import ProjectSpec
    from app.registry import Registry
    from tests.test_project_scope import make_origin
    monkeypatch.setattr(auth_mod, "cfg", {"enabled": False, "username": "admin", "password": "changeme",
                                          "secret_key": "a" * 64})
    bare = make_origin(tmp_path, "alpha", "Alpha")
    reg = Registry([ProjectSpec(key="alpha", repo=str(bare), mode="branch")], tmp_path / "cache")
    scope.set_registry(reg)
    try:
        edit_file(reg, "alpha", "PRODUCT.MD", lambda t: t.replace("# Alpha", "# Planning Alpha"), "planning title")
        _main_edit(tmp_path, bare, "PRODUCT.MD", lambda t: t.replace("# Alpha", "# Main Alpha"), "main title")
        with pytest.raises(SyncConflict):
            reg.refresh("alpha")                   # what the poller does
        page = client.get("/p").text
        assert "cannot take the default branch" in page and "resolve-go" in page
        r = client.post("/api/program/projects/alpha/resolve-sync")
        assert r.status_code == 200, r.text
        assert r.json()["merged"] is True and r.json()["files"] == ["PRODUCT.MD"]
        assert "cannot take the default branch" not in client.get("/p").text
        assert client.post("/api/program/projects/nope/resolve-sync").status_code == 404
    finally:
        scope.set_registry(None)


# ── Initiative writes never land in a local clone of the manifest repository ─

def test_an_initiative_write_to_a_cloned_manifest_is_refused_and_names_the_repository(program_repo, tmp_path, capsys):
    clone = tmp_path / "program"
    run_git(None, ["clone", "-q", program_repo, str(clone)])
    before = (clone / "PROGRAM.MD").read_text()
    assert main(["--manifest", str(clone / "PROGRAM.MD"), "initiative", "add", "Search Overhaul", "--major"]) != 0
    err = capsys.readouterr().err
    assert "is a file in a git clone" in err and f"--manifest {program_repo}" in err
    assert (clone / "PROGRAM.MD").read_text() == before


def test_an_initiative_write_through_the_repository_is_a_pushed_commit(program_repo, capsys):
    assert main(["--manifest", program_repo, "initiative", "add", "Search Overhaul", "--major"]) == 0
    bare = program_repo.removeprefix("file://")
    assert "### Search Overhaul (Major, Draft)" in run_git(None, ["--git-dir", bare, "show", "main:PROGRAM.MD"])
    assert run_git(None, ["--git-dir", bare, "log", "-1", "--format=%an|%s", "main"]) == \
        "Grace Hopper|initiative added: Search Overhaul"


def test_an_untracked_manifest_file_is_still_written_in_place(program_repo, tmp_path, capsys):
    loose = tmp_path / "loose" / "PROGRAM.MD"
    loose.parent.mkdir()
    loose.write_text(run_git(None, ["--git-dir", program_repo.removeprefix("file://"), "show", "main:PROGRAM.MD"]) + "\n")
    assert main(["--manifest", str(loose), "initiative", "add", "Search Overhaul"]) == 0
    assert "### Search Overhaul (Minor, Draft)" in loose.read_text()
