"""Program search: initiatives carry their author, and one index covers initiatives, features, open bugs and the inbox."""
import pytest

import app.auth as auth_mod
from app import overview, scope
from app.manifest import parse_initiatives, transform_add_initiative, transform_update_initiative
from app.overview import ProjectSummary, run_search, search_index
from tests.test_program_drafts import H, MANIFEST, prog  # noqa: F401  (the prog fixture)
from tests.test_program_initiatives import FakeRegistry, KNOWN, _project

BASE = "## Projects\n\n## Initiatives\n\n### Faster Checkout (Major)\nGoal: Pay in one tap.\n- web:1.1.1\n"


@pytest.fixture(autouse=True)
def disable_auth(monkeypatch):
    monkeypatch.setattr(auth_mod, "cfg", {"enabled": False, "username": "admin", "password": "changeme", "secret_key": "a" * 64})


# ── the author of an initiative ──────────────────────────────────────────────

def test_an_authored_initiative_is_stamped_once_and_read_back():
    text = transform_add_initiative(BASE, "Search", owner="sean.nilsen@trace3.com", created="2026-12-03", goal="Find things")
    assert "### Search (Minor)\nOwner: sean.nilsen@trace3.com\nCreated: 2026-12-03\nGoal: Find things" in text
    i = next(i for i in parse_initiatives(text, KNOWN) if i.name == "Search")
    assert (i.owner, i.created) == ("sean.nilsen@trace3.com", "2026-12-03")


def test_an_authored_initiative_gets_todays_date_and_one_without_an_author_gets_none():
    stamped = transform_add_initiative(BASE, "A", owner="a@x.com")
    plain = transform_add_initiative(BASE, "B")
    a = next(i for i in parse_initiatives(stamped, KNOWN) if i.name == "A")
    b = next(i for i in parse_initiatives(plain, KNOWN) if i.name == "B")
    assert len(a.created) == 10 and b.created == "" and b.owner == ""


def test_reassigning_the_author_never_changes_the_created_date():
    text = transform_add_initiative(BASE, "Search", owner="a@x.com", created="2026-12-03")
    text = transform_update_initiative(text, "Search", owner="b@x.com", created="2030-01-01", goal="New goal")
    i = next(i for i in parse_initiatives(text, KNOWN) if i.name == "Search")
    assert (i.owner, i.created, i.goal) == ("b@x.com", "2026-12-03", "New goal")


def test_an_old_initiative_can_be_given_its_created_date_once():
    text = transform_update_initiative(BASE, "Faster Checkout", owner="a@x.com", created="2026-11-01")
    i = parse_initiatives(text, KNOWN)[0]
    assert (i.owner, i.created) == ("a@x.com", "2026-11-01")


def test_a_bad_created_date_is_refused():
    from app.manifest import ManifestError
    with pytest.raises(ManifestError):
        transform_add_initiative(BASE, "X", owner="a@x.com", created="yesterday")


# ── what goes into the index ─────────────────────────────────────────────────

PRODUCT = """# Web - Product Overview

## Features

### 1. Core

#### 1.1 Pay

| WBS | Feature | Status | Value | Effort | Notes | Flag | Owner | UAT Confirmed |
| --- | ------- | ------ | ----- | ------ | ----- | ---- | ----- | ------------- |
| 1.1.1 | One-tap pay | Live | 8 | 3 | Remembers the card | | sean.nilsen@trace3.com | |
| 1.1.2 | Gift cards | Idea | | | Old idea | | | |
| 1.1.3 | Retired thing | Declined | | | Gone | | sean.nilsen@trace3.com | |
"""
BUGS = """# Bugs

## Active

| ID | Title | Severity | Status | Notes | WBS |
|----|-------|----------|--------|-------|-----|
| 1 | Card form freezes | High | Open | Safari only | 1.1.1 |
| 2 | Receipt typo | Low | Investigating | | |
| 3 | Slow totals | Medium | Resolved | Fixed, awaiting UAT | |

## Closed

| ID | Title | Notes | Resolved In |
|----|-------|-------|-------------|
| 4 | Ancient crash | Null pointer | 0.1.0 |
"""


def test_features_and_only_open_bugs_are_collected(tmp_path):
    (tmp_path / "PRODUCT.MD").write_text(PRODUCT, encoding="utf-8")
    (tmp_path / "BUGS.MD").write_text(BUGS, encoding="utf-8")
    s = ProjectSummary(key="web")
    overview._load_content(s, tmp_path)
    kinds = [(r["kind"], r["ref"]) for r in s.search_records]
    assert ("feature", "1.1.1") in kinds and ("feature", "1.1.2") in kinds
    assert ("feature", "1.1.3") not in kinds                       # declined
    assert {ref for kind, ref in kinds if kind == "bug"} == {"1", "2"}   # not Resolved, not closed
    one = next(r for r in s.search_records if r["ref"] == "1.1.1")
    assert one["owner"] == "sean.nilsen@trace3.com" and "card" in one["text"].lower()
    assert s.feature_info["1.1.1"]["owner"] == "sean.nilsen@trace3.com"


def _world():
    web = _project("web", {"1.1.1": "Live", "1.1.2": "Idea"}, [("Faster Checkout", "major", ["1.1.1"])])
    web.feature_info = {"1.1.1": {"owner": "sean.nilsen@trace3.com", "notes": "Remembers the saved card"},
                        "1.1.2": {"owner": "", "notes": ""}}
    web.search_records = [
        overview.search_record("feature", "web", "1.1.1", "One-tap pay", "Remembers the saved card", "sean.nilsen@trace3.com", "Live"),
        overview.search_record("feature", "web", "1.1.2", "Gift cards", "Old idea", "", "Idea"),
        overview.search_record("bug", "web", "1", "Card form freezes", "Safari only", "ana@trace3.com", "High")]
    web.inbox_records = [overview.search_record("inbox", "web", "i-1", "Please add wallets", "Apple pay", "sean.nilsen@trace3.com", "feature")]
    scope.set_registry(FakeRegistry("## Initiatives\n\n### Faster Checkout (Major)\nOwner: lead@trace3.com\nGoal: Pay in one tap.\n"))
    try:
        views, _ = overview.unified_initiatives([web])
    finally:
        scope.set_registry(None)
    return search_index([web], views)


def test_an_owner_finds_their_features_bugs_inbox_and_the_initiatives_they_hold_work_in():
    found = run_search(_world(), owner="sean.nilsen@trace3.com")
    assert [i["name"] for i in found["initiatives"]] == ["Faster Checkout"]
    assert [m["wbs"] for m in found["initiatives"][0]["members"]] == ["1.1.1"]
    assert {(r["kind"], r["ref"]) for r in found["records"]} == {("feature", "1.1.1"), ("inbox", "i-1")}


def test_the_initiative_author_is_searchable_too():
    found = run_search(_world(), owner="lead@trace3.com")
    assert [i["name"] for i in found["initiatives"]] == ["Faster Checkout"] and found["initiatives"][0]["members"] == []


def test_a_function_described_in_a_feature_finds_its_initiative():
    found = run_search(_world(), q="saved card")
    assert [i["name"] for i in found["initiatives"]] == ["Faster Checkout"]
    assert {r["ref"] for r in found["records"]} == {"1.1.1"}


def test_every_word_must_match_and_features_know_their_initiative():
    index = _world()
    assert run_search(index, q="saved wallets") == {"initiatives": [], "records": []}
    gift = run_search(index, q="gift")["records"]
    assert [(r["ref"], r["initiative"]) for r in gift] == [("1.1.2", "")]
    assert [r["initiative"] for r in run_search(index, q="one-tap")["records"]] == ["Faster Checkout"]


def test_the_owner_list_names_everyone_found():
    assert _world()["owners"] == ["ana@trace3.com", "lead@trace3.com", "sean.nilsen@trace3.com"]


# ── the page and the API ─────────────────────────────────────────────────────

def test_a_created_initiative_records_its_author_and_the_page_and_api_search_it(client, prog):
    reg, o = prog
    client.post("/api/program/initiatives", json={"name": "Search Overhaul", "kind": "major", "goal": "Find things."}, headers=H)
    from app.registry import run_git
    text = run_git(o["manifest"], ["show", "main:PROGRAM.MD"])
    assert "Owner: planner@example.com\nCreated: " in text
    page = client.get("/p").text
    assert 'id="ps-q"' in page and 'id="ps-data"' in page and "Added by planner@example.com" in page
    got = client.get("/api/program/search?owner=planner@example").json()
    assert [i["name"] for i in got["initiatives"]] == ["Search Overhaul"]
    listed = client.get("/api/program/initiatives?q=find+things").json()["initiatives"]
    assert [(i["name"], i["owner"]) for i in listed] == [("Search Overhaul", "planner@example.com")]
    assert client.get("/api/program/initiatives?q=nothing-like-this").json()["initiatives"] == []
    r = client.patch("/api/program/initiatives/Search Overhaul", json={"owner": "sean.nilsen@trace3.com"}, headers=H)
    assert r.status_code == 200
    assert [i["owner"] for i in client.get("/api/program/initiatives?owner=sean").json()["initiatives"]] == ["sean.nilsen@trace3.com"]


def test_the_owner_filter_is_a_text_box_with_suggestions_not_a_dropdown(client, prog):
    page = client.get("/p").text
    assert '<input type="text" id="ps-owner" list="ps-owners"' in page and 'id="ps-owner"><option' not in page
    assert '<select id="ps-owner"' not in page and '<datalist id="ps-owners">' in page
