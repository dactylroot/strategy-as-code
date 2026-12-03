"""Releasing several features at once from the program page records one release per project (app/program_actions.py)."""
from app import program_actions
from app.models import FeatureStatus
from app.registry import Registry, run_git
from app.writer import Actor
from tests.test_cli import _edit_remote, manifest, remote  # noqa: F401  (manifest is a fixture)
from tests.test_registry_writer import origin  # noqa: F401  (origin is a fixture)

ACTOR = Actor("Grace Hopper", "grace@example.com")


def _registry(manifest):  # noqa: F811
    reg = Registry.from_manifest(manifest)
    reg.expand()
    return reg


def test_a_bulk_release_is_one_entry_with_every_feature(manifest, origin, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    results = program_actions.run(_registry(manifest), [("demo", "1.1.1"), ("demo", "1.1.2")],
                                  program_actions.FeatureAction(status=FeatureStatus.released), ACTOR)
    assert [r.ok for r in results] == [True]
    about = remote(origin, "ABOUT.MD")
    assert about.count("## 0.1.0 (2026-12-03)") == 1 and "- Login" in about and "- Logout" in about
    assert remote(origin, "PRODUCT.MD").count("| Released |") == 2


def test_a_bulk_release_that_needs_a_headline_is_reported_and_commits_nothing(manifest, origin, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STRATEGY_TODAY", "2026-12-03")
    _edit_remote(origin, tmp_path, "ABOUT.MD", lambda t: t.replace("# Changelog\n", "# Changelog\n\n## 0.4.96 (2026-11-21)\n\n**Bug fixes**\n\n- x\n", 1)
                 .replace("### Auth Push (Major)", "### Auth Push (Minor)").replace("- other:1.1.1\n", ""))
    before = run_git(origin, ["rev-parse", "main"])
    results = program_actions.run(_registry(manifest), [("demo", "1.1.1"), ("demo", "1.1.2")],
                                  program_actions.FeatureAction(status=FeatureStatus.released), ACTOR)
    assert not results[0].ok and "headline" in results[0].error
    assert run_git(origin, ["rev-parse", "main"]) == before
    results = program_actions.run(_registry(manifest), [("demo", "1.1.1"), ("demo", "1.1.2")],
                                  program_actions.FeatureAction(status=FeatureStatus.released, headline="Signing in and out work together."), ACTOR)
    assert results[0].ok and "## 0.5.0 (2026-12-03)\n\nSigning in and out work together." in remote(origin, "ABOUT.MD")
