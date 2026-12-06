import os
from pathlib import Path

import pytest

from app.cli import CliError, find_manifest, main
from app.registry import run_git
from tests.test_registry_writer import PRODUCT, _git, origin  # noqa: F401  (origin is a fixture)

BUGS = """\
# Bugs

## Active

| ID | Title | Severity | Status | Notes | WBS | Fix Version | Owner | UAT Confirmed | GH Issue |
|----|-------|----------|--------|-------|-----|-------------|-------|----------------|----------|
| 1 | Existing | Low | Open | n | | | | | |
| 2 | Tied to login | Low | Open | n | 1.1.1 | | | | |
| 3 | Tied to logout | Low | Open | n | 1.1.2 | | | | |

## Closed

| ID | Title | Notes | Resolved In | GH Issue |
|----|-------|-------|-------------|----------|
"""


ABOUT = """\
# Changelog

# Roadmap

## Initiatives

### Auth Push (Major)
- 1.1.1
- 1.1.2
- other:1.1.1

## Backlog
- Mobile
"""

MORE = """
#### 1.2 Reporting

| WBS | Feature | Status | Value | Effort | Notes |
| --- | ------- | ------ | ----- | ------ | ----- |
| 1.2.1 | Export | Idea | | | |
"""


@pytest.fixture()
def manifest(tmp_path, origin, monkeypatch):  # noqa: F811
    # Put planning files in a subfolder of the repo, as revops/program does.
    work = tmp_path / "seed2"
    run_git(None, ["clone", "-q", str(origin), str(work)])
    (work / "plan").mkdir()
    _git(work, "mv", "PRODUCT.MD", "plan/PRODUCT.MD")
    (work / "plan" / "BUGS.MD").write_text(BUGS)
    (work / "plan" / "ABOUT.MD").write_text(ABOUT)
    product = (work / "plan" / "PRODUCT.MD")
    text = product.read_text()
    text = text.replace("| 1.1.1 | Login | Idea | 8 | 3 | first |", "| 1.1.1 | Login | Live | 8 | 3 | first | gap | Ada | Yes |")
    product.write_text(text + MORE)
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "layout")
    _git(work, "push", "-q", "origin", "main")
    m = tmp_path / "PROGRAM.MD"
    m.write_text(
        "## Projects\n\n| Key | Repo / Path | Planning Dir | Mode |\n| --- | --- | --- | --- |\n"
        f"| demo | {origin} | plan | direct |\n", encoding="utf-8")
    monkeypatch.setenv("STRATEGY_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("STRATEGY_ACTOR", "Grace Hopper <grace@example.com>")
    return m


def remote(origin, name):
    return run_git(origin, ["show", f"main:plan/{name}"])


def test_feature_status_commits_as_actor(manifest, origin, capsys):
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "live"]) == 0
    assert "demo: feature 1.1.1 -> Live (main @" in capsys.readouterr().out
    assert "| 1.1.1 | Login | Live |" in remote(origin, "PRODUCT.MD")
    assert run_git(origin, ["log", "-1", "--format=%an <%ae>|%s", "main"]) == \
        "Grace Hopper <grace@example.com>|feature 1.1.1 -> Live"


def test_released_requires_uat_flag(manifest, origin, capsys):
    before = run_git(origin, ["rev-parse", "main"])
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released"]) == 1
    assert "--uat-approved" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved"]) == 0


def test_notes_and_score(manifest, origin):
    assert main(["--manifest", str(manifest), "feature", "notes", "1.1.2", "Does the thing"]) == 0
    assert main(["--manifest", str(manifest), "feature", "score", "1.1.2", "9"]) == 0
    row = [l for l in remote(origin, "PRODUCT.MD").splitlines() if l.startswith("| 1.1.2 ")][0]
    assert "Does the thing" in row and "| 9 |" in row


def test_unknown_wbs_fails_cleanly(manifest, origin, capsys):
    before = run_git(origin, ["rev-parse", "main"])
    assert main(["--manifest", str(manifest), "feature", "status", "9.9.9", "live"]) == 1
    assert "9.9.9" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before


def test_bug_lifecycle(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["bug", "add", "Crash on save", "--severity", "high"]) == 0
    assert "| 4 | Crash on save | High | Open |" in remote(origin, "BUGS.MD")
    assert main(base + ["bug", "status", "4", "resolved", "--fix", "0.4.2"]) == 0
    assert "Resolved" in remote(origin, "BUGS.MD") and "0.4.2" in remote(origin, "BUGS.MD")
    assert main(base + ["bug", "close", "4", "--resolved-in", "0.4.2"]) == 0
    active, closed = remote(origin, "BUGS.MD").split("## Closed")
    assert "Crash on save" not in active and "Crash on save" in closed


def test_chart_is_off_by_default_and_opt_in(manifest, origin, tmp_path, monkeypatch):
    stub = tmp_path / "gen.py"
    stub.write_text("import os; d=os.environ['PROJECT_DIR']; open(d+'/docs/wbs.html','w').write('chart')\n")
    monkeypatch.setenv("GEN_WBS_SCRIPT", str(stub))
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "status", "1.1.1", "live"]) == 0
    assert run_git(origin, ["ls-tree", "-r", "--name-only", "main"]).count("wbs.html") == 0
    assert main(base + ["--chart", "feature", "status", "1.1.2", "live"]) == 0
    assert "plan/docs/wbs.html" in run_git(origin, ["ls-tree", "-r", "--name-only", "main"])
    # the status change and the chart are one commit
    assert run_git(origin, ["show", "--stat", "--format=", "main"]).count("|") == 2


def test_several_projects_need_a_choice(manifest, origin, capsys):
    manifest.write_text(manifest.read_text() + f"| other | {origin} | plan | direct |\n")
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "live"]) == 1
    assert "--project" in capsys.readouterr().err
    assert main(["--manifest", str(manifest), "-p", "demo", "feature", "status", "1.1.1", "live"]) == 0


def test_find_manifest_walks_up_and_checks_program_subfolder(tmp_path):
    (tmp_path / "program").mkdir()
    (tmp_path / "program" / "PROGRAM.MD").write_text("x")
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    assert find_manifest(None, deep) == tmp_path / "program" / "PROGRAM.MD"
    with pytest.raises(CliError):
        find_manifest(str(tmp_path / "nope.md"))


def test_feature_add_assigns_next_wbs_and_names_it_in_the_commit(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "add", "1.2", "Dashboards", "--value", "7", "--notes", "charts"]) == 0
    assert "feature 1.2.2 added: Dashboards" in capsys.readouterr().out
    assert "| 1.2.2 | Dashboards | Idea | 7 |" in remote(origin, "PRODUCT.MD")
    assert run_git(origin, ["log", "-1", "--format=%s", "main"]) == "feature 1.2.2 added: Dashboards"
    assert main(base + ["feature", "add", "1.2", "More"]) == 0
    assert "| 1.2.3 | More |" in remote(origin, "PRODUCT.MD")


def test_feature_add_rejects_bad_input_and_unknown_area(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["feature", "add", "1.2", "a | b"]) == 1
    assert main(base + ["feature", "add", "1.2", "x", "--notes", "p|q"]) == 1
    assert main(base + ["feature", "add", "7.7", "x"]) == 1
    assert "7.7" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before


def test_feature_move_is_one_commit_that_rewrites_references(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "move", "1.1.1", "1.2"]) == 0
    out = capsys.readouterr().out
    assert "feature 1.1.1 moved to 1.2.2" in out
    assert "demo:1.1.1 are not updated" in out
    product = remote(origin, "PRODUCT.MD")
    row = [l for l in product.splitlines() if l.startswith("| 1.2.2 ")][0]
    assert "Login" in row and "gap" in row and "Ada" in row and "Yes" in row   # flag/owner/UAT carried
    assert "| 1.1.1 |" not in product
    about = remote(origin, "ABOUT.MD")
    assert "- 1.2.2\n- 1.1.2\n- other:1.1.1" in about                       # other project's ref untouched
    bugs = remote(origin, "BUGS.MD")
    assert "| 2 | Tied to login | Low | Open | n | 1.2.2 |" in bugs
    assert "| 3 | Tied to logout | Low | Open | n | 1.1.2 |" in bugs          # unrelated bug untouched
    assert run_git(origin, ["rev-list", "--count", "HEAD~1..main"]) == "1"      # one commit for all three files
    assert run_git(origin, ["log", "-1", "--format=%s", "main"]) == "feature 1.1.1 moved to 1.2.2"


def test_feature_move_warns_about_leftover_mentions(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "notes", "1.1.2", "depends on 1.1.1"]) == 0
    capsys.readouterr()
    assert main(base + ["feature", "move", "1.1.1", "1.2"]) == 0
    assert "1 other mention(s) of 1.1.1" in capsys.readouterr().out


def test_feature_move_unknown_feature_changes_nothing(manifest, origin, capsys):
    before = run_git(origin, ["rev-parse", "main"])
    assert main(["--manifest", str(manifest), "feature", "move", "9.9.9", "1.2"]) == 1
    assert run_git(origin, ["rev-parse", "main"]) == before


def test_merge_driver_install_configures_git_and_attributes(tmp_path):
    import subprocess
    from app.cli import install_merge_driver
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    msg = install_merge_driver(tmp_path)
    assert "commit it" in msg
    attrs = (tmp_path / ".gitattributes").read_text()
    assert "PRODUCT.MD merge=strategy-rows" in attrs and "BUGS.MD merge=strategy-rows" in attrs
    driver = subprocess.run(["git", "config", "merge.strategy-rows.driver"], cwd=tmp_path,
                            capture_output=True, text=True).stdout
    assert "mergedriver.py" in driver and "%O %A %B %P" in driver
    assert "already set" in install_merge_driver(tmp_path)       # idempotent


def _deps_manifest(tmp_path, rows):
    m = tmp_path / "PROGRAM.MD"
    m.write_text("## Projects\n\n| Key | Repo / Path | Depends On |\n| --- | --- | --- |\n"
                 + "".join(f"| {k} | /tmp/{k} | {d} |\n" for k, d in rows))
    return m


def test_deps_walks_depth_first_and_marks_shared_dependencies_once(tmp_path, capsys):
    m = _deps_manifest(tmp_path, [("a", ""), ("b", "a"), ("c", "a, b"), ("d", "c")])
    assert main(["--manifest", str(m), "deps", "d"]) == 0
    assert capsys.readouterr().out.splitlines() == ["d", "  c", "    a", "    b", "      a (already listed above)"]
    assert main(["--manifest", str(m), "deps", "a", "--up"]) == 0
    assert capsys.readouterr().out.splitlines() == ["a", "  b", "    c", "      d", "  c (already listed above)"]


def test_deps_stops_at_the_depth_cap_and_refuses_a_larger_one(tmp_path, capsys):
    m = _deps_manifest(tmp_path, [("a", ""), ("b", "a"), ("c", "b"), ("d", "c"), ("e", "d")])
    assert main(["--manifest", str(m), "deps", "e"]) == 0
    assert capsys.readouterr().out.splitlines() == ["e", "  d", "    c", "      b (more beyond 3 levels)"]
    assert main(["--manifest", str(m), "deps", "e", "--depth", "9"]) == 1
    assert "between 0 and 3" in capsys.readouterr().err
    assert main(["--manifest", str(m), "deps", "zzz"]) == 1


def test_walk_terminates_on_a_cycle_even_though_the_manifest_rejects_one():
    from app.manifest import ProjectSpec, walk
    specs = [ProjectSpec(key="a", repo="/a", depends_on=("b",)), ProjectSpec(key="b", repo="/b", depends_on=("a",))]
    assert [(v.key, v.repeat) for v in walk(specs, "a")] == [("a", False), ("b", False), ("a", True)]


def test_initiative_commands_draft_send_and_break_out(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["initiative", "add", "Search Overhaul", "--major", "--goal", "Find things.",
                        "--success", "Under 300 ms", "--ask", "demo=Index API"]) == 0
    assert "initiative Search Overhaul added (written to the manifest file, not versioned)" in capsys.readouterr().out
    text = manifest.read_text()
    assert "### Search Overhaul (Major, Draft)" in text and "Goal: Find things." in text and "Ask demo: Index API" in text

    assert main(base + ["initiative", "list"]) == 0
    out = capsys.readouterr().out
    assert "Search Overhaul (major)  Draft  draft" in out and "asked demo: Drafted  Index API" in out

    assert main(base + ["initiative", "send", "Search Overhaul"]) == 0
    assert "demo: sent" in capsys.readouterr().out
    (item,) = [f for f in run_git(origin, ["ls-tree", "-r", "--name-only", "main"]).splitlines() if "/.planning/inbox/" in f]
    item_id = item.rsplit("/", 1)[1][:-3]
    assert main(base + ["initiative", "send", "Search Overhaul"]) == 0
    assert "demo: skipped, already sent" in capsys.readouterr().out

    assert main(base + ["inbox", "breakout", item_id, "--feature", "1.1:Index API:8", "--feature", "1.2:Query planner"]) == 0
    assert "became: 2 features" in capsys.readouterr().out
    assert "Index API" in remote(origin, "PRODUCT.MD") and "### Search Overhaul (Major)" in remote(origin, "ABOUT.MD")

    assert main(base + ["initiative", "set", "Search Overhaul", "--minor", "--goal", "", "--publish", "--clear-asks"]) == 0
    capsys.readouterr()
    text = manifest.read_text()
    assert "### Search Overhaul (Minor)" in text and "Goal:" not in text and "Ask demo" not in text
    assert main(base + ["initiative", "remove", "Search Overhaul"]) == 0
    assert "Search Overhaul" not in manifest.read_text()


def test_initiative_commands_reject_unknown_projects_and_bad_features(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["initiative", "add", "X", "--ask", "nope"]) == 1
    assert "unknown project(s): nope" in capsys.readouterr().err
    assert main(base + ["initiative", "add", "X", "--member", "demo"]) == 1
    assert "PROJECT:WBS" in capsys.readouterr().err
    assert main(base + ["initiative", "send", "Missing"]) == 1
    assert "no initiative named" in capsys.readouterr().err
    assert main(base + ["inbox", "breakout", "abc", "--feature", "noname"]) == 1
    assert "PREFIX:NAME" in capsys.readouterr().err


def test_inbox_breakout_can_link_existing_features(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["initiative", "add", "Auth Work", "--major", "--ask", "demo"]) == 0
    assert main(base + ["initiative", "send", "Auth Work"]) == 0
    capsys.readouterr()
    (item,) = [f for f in run_git(origin, ["ls-tree", "-r", "--name-only", "main"]).splitlines() if "/.planning/inbox/" in f]
    item_id = item.rsplit("/", 1)[1][:-3]
    assert main(base + ["inbox", "breakout", item_id, "--link", "9.9.9"]) == 1
    assert "no such feature to link: 9.9.9" in capsys.readouterr().err
    assert main(base + ["inbox", "breakout", item_id, "--link", "1.1.1"]) == 0
    out = capsys.readouterr().out
    assert "became: linked 1 existing: 1.1.1" in out
    assert "Auth Work is complete but not recorded in the changelog: strategy initiative complete" in out     # 1.1.1 is Live
    assert "- 1.1.1" in remote(origin, "ABOUT.MD")


def test_structure_commands_define_the_wbs_check_the_scope_summary_and_renumber(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["structure", "show"]) == 0
    assert "1.1 Auth (" in capsys.readouterr().out
    assert main(base + ["structure", "sub", "add", "1", "Billing"]) == 0
    assert "#### 1.3 Billing" in remote(origin, "PRODUCT.MD")
    assert main(base + ["structure", "area", "add", "Ops"]) == 0
    assert main(base + ["structure", "sub", "add", "2", "Deploy"]) == 0
    assert main(base + ["structure", "sub", "rename", "2.1", "Release"]) == 0
    assert "### 2. Ops" in remote(origin, "PRODUCT.MD") and "#### 2.1 Release" in remote(origin, "PRODUCT.MD")
    assert main(base + ["structure", "sub", "remove", "1.1"]) == 1            # holds features
    assert "still holds" in capsys.readouterr().err
    capsys.readouterr()
    assert main(base + ["structure", "check"]) == 1                            # no Product Scope group for the areas yet
    assert "no Product Scope group" in capsys.readouterr().err
    assert main(base + ["structure", "renumber", "1.2", "1.4"]) == 0           # leaves a gap, then
    product = remote(origin, "PRODUCT.MD")
    assert "#### 1.4 Reporting" in product and "| 1.4.1 | Export |" in product and "| 1.2.1 |" not in product
    assert main(base + ["structure", "check"]) == 1
    assert "no 1.2" in capsys.readouterr().err


def test_structure_merge_and_move_carry_features_and_references_in_one_commit(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["structure", "area", "add", "Ops"]) == 0
    assert main(base + ["structure", "sub", "add", "2", "Deploy"]) == 0
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["structure", "sub", "merge", "1.2", "--into", "2.1", "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out and run_git(origin, ["rev-parse", "main"]) == before
    assert main(base + ["structure", "sub", "merge", "1.2", "--into", "1.2"]) == 1       # into itself
    assert "itself" in capsys.readouterr().err
    assert main(base + ["structure", "move", "1.1.1", "--into", "2.1"]) == 0
    assert "1.1.1 -> 2.1.1" in capsys.readouterr().out
    assert main(base + ["structure", "sub", "merge", "1.2", "--into", "2.1"]) == 0
    out = capsys.readouterr().out
    assert "1.2 removed" in out and "-> 2.1." in out
    product = remote(origin, "PRODUCT.MD")
    assert "#### 1.2 " not in product and "| 1.2.1 |" not in product
    assert run_git(origin, ["log", "-1", "--format=%s", "main"]).startswith("WBS: sub-area 1.2 moved into 2.1")


def test_structure_sub_move_puts_a_sub_area_under_another_area(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["structure", "area", "add", "Ops"]) == 0
    assert main(base + ["structure", "sub", "move", "1.2", "--to-area", "2", "--dry-run"]) == 0
    assert "1.2 is now 2.1" in capsys.readouterr().out and "#### 1.2 " in remote(origin, "PRODUCT.MD")
    assert main(base + ["structure", "sub", "move", "1.2", "--to-area", "1"]) == 1
    assert "already in area" in capsys.readouterr().err
    assert main(base + ["structure", "sub", "move", "1.2", "--to-area", "2"]) == 0
    product = remote(origin, "PRODUCT.MD")
    assert "#### 2.1 Reporting" in product and "#### 1.2 " not in product and "| 2.1.1 | Export |" in product


def test_score_can_be_cleared(manifest, origin):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "score", "1.1.2", "9", "4"]) == 0
    assert main(base + ["feature", "score", "1.1.2", ""]) == 0
    row = next(l for l in remote(origin, "PRODUCT.MD").splitlines() if l.startswith("| 1.1.2 |"))
    assert row.split("|")[4].strip() == "" and row.split("|")[5].strip() == ""


def test_decline_retires_a_feature_and_keeps_old_notes(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "score", "1.1.2", "8", "5"]) == 0
    assert main(base + ["feature", "decline", "1.1.2", "--reason", "Covered by 1.1.1."]) == 0
    assert "feature 1.1.2 declined" in capsys.readouterr().out
    row = next(l for l in remote(origin, "PRODUCT.MD").splitlines() if l.startswith("| 1.1.2 |"))
    cells = [c.strip() for c in row.split("|")]
    assert cells[3] == "Declined" and cells[4] == "" and cells[5] == ""
    assert cells[6].startswith("Declined (") and "Covered by 1.1.1." in cells[6]


def test_decline_needs_a_reason(manifest):
    with pytest.raises(SystemExit):
        main(["--manifest", str(manifest), "feature", "decline", "1.1.2"])


def test_find_manifest_finds_program_planning_clone_beside_projects(tmp_path):
    (tmp_path / "program-planning").mkdir()
    (tmp_path / "program-planning" / "PROGRAM.MD").write_text("x")
    (tmp_path / "hub").mkdir()
    assert find_manifest(None, tmp_path / "hub") == tmp_path / "program-planning" / "PROGRAM.MD"


def test_reinstate_undoes_a_decline(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "decline", "1.1.2", "--reason", "Covered by 1.1.1"]) == 0
    assert main(base + ["feature", "reinstate", "1.1.2"]) == 0
    assert "feature 1.1.2 reinstated" in capsys.readouterr().out
    row = next(l for l in remote(origin, "PRODUCT.MD").splitlines() if l.startswith("| 1.1.2 |"))
    cells = [c.strip() for c in row.split("|")]
    assert cells[3] == "Idea" and cells[6].startswith("Reinstated (") and "Covered by 1.1.1" in cells[6]
    assert main(base + ["feature", "reinstate", "1.1.2"]) == 1


def test_feature_rename_keeps_code_and_other_cells(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "rename", "1.1.1", "Single Sign-On"]) == 0
    assert "feature 1.1.1 renamed: Single Sign-On" in capsys.readouterr().out
    row = next(l for l in remote(origin, "PRODUCT.MD").splitlines() if l.startswith("| 1.1.1 |"))
    cells = [c.strip() for c in row.split("|")]
    assert cells[2] == "Single Sign-On" and cells[3] == "Live" and cells[4] == "8" and "Ada" in row


def test_feature_rename_rejects_pipe_and_unknown(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["feature", "rename", "1.1.1", "A | B"]) == 1
    assert main(base + ["feature", "rename", "9.9.9", "Nope"]) == 1
    assert run_git(origin, ["rev-parse", "main"]) == before


def test_feature_initiative_add_create_and_remove(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "initiative", "1.2.1", "auth push"]) == 0   # existing, matched ignoring case
    about = remote(origin, "ABOUT.MD")
    assert "### Auth Push (Major)" in about and "- 1.2.1" in about and "- other:1.1.1" in about
    capsys.readouterr()
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["feature", "initiative", "1.2.1", "Reporting Pack", "--major"]) == 1   # unknown: not created
    assert "--create" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before
    assert main(base + ["feature", "initiative", "1.2.1", "Reporting Pack", "--major", "--create"]) == 0
    out = capsys.readouterr().out
    assert "also listed under: Auth Push" in out
    assert "### Reporting Pack (Major)" in remote(origin, "ABOUT.MD")
    assert main(base + ["feature", "initiative", "1.2.1", "Auth Push", "--remove"]) == 0
    about = remote(origin, "ABOUT.MD")
    auth = about.split("### Auth Push")[1].split("###")[0]
    assert "1.2.1" not in auth and "1.1.1" in auth


def test_feature_initiative_takes_a_name_declared_in_the_manifest_repository(manifest, origin, monkeypatch):
    """The local PROGRAM.MD can lag the manifest repository that `initiative add` writes to; a name declared there is known."""
    from app import cli as cli_mod
    from app.manifest import ProgramInitiative
    declared = ProgramInitiative("Funnel Ready", "minor", (), ("Reps Ready",), (), False)

    class Remote:
        def initiatives(self):
            return [declared]
    monkeypatch.setattr(cli_mod, "_program_registry", lambda args: Remote())
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "initiative", "1.2.1", "reps ready"]) == 0     # an alias, matched ignoring case
    assert "### reps ready (Minor)" in remote(origin, "ABOUT.MD")


def test_feature_initiative_unknown_feature_or_membership(manifest, origin, capsys):
    base = ["--manifest", str(manifest)]
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["feature", "initiative", "9.9.9", "Auth Push"]) == 1
    assert main(base + ["feature", "initiative", "1.2.1", "Auth Push", "--remove"]) == 1
    assert main(base + ["feature", "initiative", "1.2.1", "Nope", "--remove"]) == 1
    assert run_git(origin, ["rev-parse", "main"]) == before


def _edit_remote(origin, tmp_path, name, fn):
    work = tmp_path / f"edit-{name}"
    run_git(None, ["clone", "-q", str(origin), str(work)])
    path = work / "plan" / name
    path.write_text(fn(path.read_text()))
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", f"edit {name}")
    _git(work, "push", "-q", "origin", "main")


def test_releasing_a_feature_records_the_version_in_the_same_commit(manifest, origin, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved",
                 "--summary", "Sign in with your work account"]) == 0
    out = capsys.readouterr().out
    assert "release 0.1.0 (minor): ABOUT.MD changelog updated" in out
    about = remote(origin, "ABOUT.MD")
    assert "## 0.1.0 (2026-12-03)" in about and "**1.1 Auth**\n\n- Sign in with your work account" in about
    assert "| 1.1.1 | Login | Released |" in remote(origin, "PRODUCT.MD")
    assert run_git(origin, ["show", "--stat", "--format=%s", "main"]).count("ABOUT.MD") == 1       # one commit holds both files
    assert run_git(origin, ["log", "-1", "--format=%s", "main"]) == "feature 1.1.1 -> Released"


def test_a_second_release_the_same_day_joins_the_entry(manifest, origin, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    for wbs in ("1.1.1", "1.1.2"):
        assert main(["--manifest", str(manifest), "feature", "status", wbs, "released", "--uat-approved"]) == 0
    about = remote(origin, "ABOUT.MD")
    assert about.count("## 0.1.0") == 1 and "- Login" in about and "- Logout" in about


def test_a_release_that_completes_an_initiative_needs_a_headline(manifest, origin, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    _edit_remote(origin, tmp_path, "ABOUT.MD", lambda t: t.replace("# Changelog\n", "# Changelog\n\n## 0.4.96 (2026-11-21)\n\n**Bug fixes**\n\n- x\n", 1)
                 .replace("### Auth Push (Major)", "### Auth Push (Minor)").replace("- other:1.1.1\n", ""))
    _edit_remote(origin, tmp_path, "PRODUCT.MD", lambda t: t.replace("| 1.1.2 | Logout | Idea", "| 1.1.2 | Logout | Live"))
    before = run_git(origin, ["rev-parse", "main"])
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved"]) == 1
    assert "--headline" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before            # nothing was committed
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved",
                 "--headline", "Signing in and out now work together."]) == 0
    assert "release 0.5.0 (minor; completes Auth Push)" in capsys.readouterr().out
    about = remote(origin, "ABOUT.MD")
    assert "## 0.5.0 (2026-12-03)\n\nSigning in and out now work together." in about and "<!-- completes: Auth Push -->" in about


def test_no_changelog_marks_an_internal_release_with_no_version(manifest, origin, capsys):
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved", "--no-changelog"]) == 0
    assert "release" not in capsys.readouterr().out
    assert remote(origin, "ABOUT.MD").strip() == ABOUT.strip()
    assert "| 1.1.1 | Login | Released |" in remote(origin, "PRODUCT.MD")


def test_releasing_a_row_that_is_already_released_records_nothing_more(manifest, origin, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved"]) == 0
    first = remote(origin, "ABOUT.MD")
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.1", "released", "--uat-approved"]) == 0
    assert remote(origin, "ABOUT.MD") == first


def test_statuses_other_than_released_do_not_touch_the_changelog(manifest, origin):
    assert main(["--manifest", str(manifest), "feature", "status", "1.1.2", "live"]) == 0
    assert remote(origin, "ABOUT.MD").strip() == ABOUT.strip()


def test_a_decline_that_completes_an_initiative_records_its_release(manifest, origin, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    _edit_remote(origin, tmp_path, "ABOUT.MD", lambda t: t.replace("# Changelog\n", "# Changelog\n\n## 0.4.96 (2026-11-21)\n\n**Bug fixes**\n\n- x\n", 1)
                 .replace("### Auth Push (Major)", "### Auth Push (Minor)").replace("- other:1.1.1\n", ""))
    before = run_git(origin, ["rev-parse", "main"])
    assert main(["--manifest", str(manifest), "feature", "decline", "1.1.2", "--reason", "Covered by 1.1.1"]) == 1
    assert "--headline" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before            # nothing was committed
    assert main(["--manifest", str(manifest), "feature", "decline", "1.1.2", "--reason", "Covered by 1.1.1",
                 "--headline", "Signing in is done."]) == 0
    assert "release 0.5.0 (minor; completes Auth Push)" in capsys.readouterr().out
    about = remote(origin, "ABOUT.MD")
    assert "## 0.5.0 (2026-12-03)\n\nSigning in is done." in about and "<!-- completes: Auth Push -->" in about
    assert "Logout" not in about
    assert run_git(origin, ["show", "--stat", "--format=%s", "main"]).count("ABOUT.MD") == 1       # one commit holds both files


def test_a_decline_that_completes_nothing_leaves_the_changelog(manifest, origin):
    assert main(["--manifest", str(manifest), "feature", "decline", "1.1.2", "--reason", "Covered by 1.1.1"]) == 0
    assert remote(origin, "ABOUT.MD").strip() == ABOUT.strip()


def _minor_auth_push(origin, tmp_path):
    _edit_remote(origin, tmp_path, "ABOUT.MD", lambda t: t.replace("# Changelog\n", "# Changelog\n\n## 0.4.96 (2026-11-21)\n\n**Bug fixes**\n\n- x\n", 1)
                 .replace("### Auth Push (Major)", "### Auth Push (Minor)").replace("- other:1.1.1\n", ""))


def test_removing_the_last_open_member_notes_the_completion_and_initiative_complete_records_it(manifest, origin, tmp_path, capsys,
                                                                                             monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    _minor_auth_push(origin, tmp_path)
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "initiative", "1.1.2", "Auth Push", "--remove"]) == 0
    assert "note: initiative Auth Push is complete but not recorded" in capsys.readouterr().out
    assert "completes" not in remote(origin, "ABOUT.MD")
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["initiative", "complete", "Auth Push"]) == 1
    assert "--headline" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before
    assert main(base + ["initiative", "complete", "auth push", "--headline", "Signing in is done."]) == 0
    assert "demo: initiative Auth Push complete" in (out := capsys.readouterr().out) and "release 0.5.0 (minor)" in out
    about = remote(origin, "ABOUT.MD")
    assert "## 0.5.0 (2026-12-03)\n\nSigning in is done.\n\n<!-- completes: Auth Push -->\n\n## 0.4.96" in about      # no feature bullet
    assert main(base + ["initiative", "complete", "Auth Push", "--headline", "Again."]) == 1
    assert "already recorded" in capsys.readouterr().err


def test_initiative_complete_refuses_an_open_or_unknown_initiative(manifest, origin, tmp_path, capsys):
    _minor_auth_push(origin, tmp_path)
    base = ["--manifest", str(manifest)]
    assert main(base + ["initiative", "complete", "Auth Push", "--headline", "x"]) == 1
    assert "not complete" in capsys.readouterr().err
    assert main(base + ["initiative", "complete", "Nope", "--headline", "x"]) == 1
    assert "no initiative named 'Nope'" in capsys.readouterr().err


def test_adding_a_finished_feature_records_the_completion_when_given_a_headline(manifest, origin, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    _minor_auth_push(origin, tmp_path)
    base = ["--manifest", str(manifest)]
    assert main(base + ["feature", "initiative", "1.1.1", "Login Polish", "--create"]) == 0       # 1.1.1 is Live: complete, not recorded
    assert "Login Polish is complete but not recorded" in capsys.readouterr().out
    assert main(base + ["feature", "initiative", "1.1.1", "Login Polish", "--headline", "Signing in is smoother."]) == 0
    assert "release 0.5.0 (minor; completes Login Polish)" in capsys.readouterr().out
    assert "<!-- completes: Login Polish -->" in remote(origin, "ABOUT.MD")
    before = run_git(origin, ["rev-parse", "main"])
    assert main(base + ["feature", "initiative", "1.2.1", "Auth Push", "--headline", "x"]) == 1       # 1.2.1 is an Idea: still open
    assert "--headline was given but initiative 'Auth Push' is not complete" in capsys.readouterr().err
    assert run_git(origin, ["rev-parse", "main"]) == before
