"""Releasing a feature in the web UI records the version the way the CLI does (app/routers/api.py patch_feature)."""
from datetime import date


def _about(tmp_project):
    return (tmp_project / "ABOUT.MD").read_text(encoding="utf-8")


def test_a_release_joins_the_in_progress_entry_in_the_same_request(client, tmp_project):
    r = client.patch("/api/features/1.1.2", json={"status": "Released", "release_summary": "Signing out ends every session"})
    assert r.status_code == 200
    about = _about(tmp_project)
    assert about.count("## 0.2.0 (in progress)") == 1 and "- Signing out ends every session" in about
    assert "| Released |" in (tmp_project / "PRODUCT.MD").read_text(encoding="utf-8")


def test_a_release_that_completes_a_minor_initiative_needs_a_headline_and_changes_nothing_without_it(client, tmp_project):
    (tmp_project / "ABOUT.MD").write_text(
        "# Changelog\n\n## 0.2.0 (2026-11-01)\n\n**Bug fixes**\n\n- x\n\n# Roadmap\n\n## Initiatives\n\n### Reporting Push (Minor)\n- 1.2.2\n\n## Backlog\n- Dark mode\n",
        encoding="utf-8")
    before = (tmp_project / "PRODUCT.MD").read_text(encoding="utf-8")
    r = client.patch("/api/features/1.2.2", json={"status": "Released"})
    assert r.status_code == 422 and "headline" in r.json()["detail"]
    assert (tmp_project / "PRODUCT.MD").read_text(encoding="utf-8") == before      # the status did not change either
    r = client.patch("/api/features/1.2.2", json={"status": "Released", "release_headline": "Reports are now one click away."})
    assert r.status_code == 200
    about = _about(tmp_project)
    assert f"## 0.3.0 ({date.today().isoformat()})\n\nReports are now one click away." in about
    assert "<!-- completes: Reporting Push -->" in about


def test_no_changelog_releases_without_an_entry(client, tmp_project):
    before = _about(tmp_project)
    assert client.patch("/api/features/1.1.2", json={"status": "Released", "no_changelog": True}).status_code == 200
    assert _about(tmp_project) == before


def test_other_statuses_leave_the_changelog_alone(client, tmp_project):
    before = _about(tmp_project)
    assert client.patch("/api/features/1.1.2", json={"status": "Live"}).status_code == 200
    assert _about(tmp_project) == before
