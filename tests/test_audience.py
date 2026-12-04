"""The Audience column: a feature marked `internal` is technical work that contributors never see and that a release
leaves out of the changelog. Blank (the default) is user-facing."""
from app import contributor, releases
from app.models import BugDoc, BugItem, BugSeverity, BugStatus, NewFeature
from app.parsers import product as product_parser
from tests.test_contributor import ADA, as_user, hub_mode  # noqa: F401
from tests.test_project_scope import program  # noqa: F401
from tests.test_releases import PRIOR, PRODUCT, ROADMAP, TODAY


def feature(text, wbs):
    return next(f for f in product_parser._parse_text(text).all_features if f.wbs == wbs)


def test_a_feature_is_user_facing_until_marked_internal_and_back():
    assert not feature(PRODUCT, "1.1.2").internal
    text = product_parser.transform_feature_audience(PRODUCT, "1.1.2", True)
    assert feature(text, "1.1.2").internal
    row = next(line for line in text.splitlines() if line.startswith("| 1.1.2 |"))
    assert row.endswith("| internal |") and len(row.split("|")) - 2 == 12
    head = text.split("#### 1.1 Auth")[1].split("| 1.1.1 |")[0]
    names, rule = [l for l in head.splitlines() if l.startswith("|")]
    assert names.endswith("| Audience |") and names.count("|") == rule.count("|") == 13   # header and rule both widened
    assert "| Audience |" not in text.split("#### 1.2 Reports")[1]                          # other tables untouched
    back = product_parser.transform_feature_audience(text, "1.1.2", False)
    assert not feature(back, "1.1.2").internal
    assert not next(line for line in back.splitlines() if line.startswith("| 1.1.2 |")).endswith("|  |")


def test_other_edits_keep_the_audience():
    text = product_parser.transform_feature_audience(PRODUCT, "1.1.2", True)
    text = product_parser.transform_feature_notes(text, "1.1.2", "plumbing")
    text = product_parser.transform_feature_owner(text, "1.1.2", "ada@example.com")
    assert feature(text, "1.1.2").internal and feature(text, "1.1.2").notes == "plumbing"
    moved, f = product_parser.transform_move_feature(text, "1.1.2", "1.2")
    assert feature(moved, f.wbs).internal


def test_a_new_feature_can_start_internal():
    text, f = product_parser.transform_add_feature(PRODUCT, NewFeature(wbs_prefix="1.2", name="Schema tests", internal=True))
    assert f.internal and feature(text, f.wbs).internal
    text, g = product_parser.transform_add_feature(text, NewFeature(wbs_prefix="1.2", name="Export to PDF"))
    assert not feature(text, g.wbs).internal


def test_a_piped_note_still_reads_with_the_audience_column():
    row = "| 1.1.2 | Logout | Live | 5 | 2 | a | b |  | ada@example.com |  | 2026-01-01 | 2026-01-02 | internal |"
    text = PRODUCT.replace("| 1.1.2 | Logout | Live | 5 | 2 | n |", row)
    f = feature(text, "1.1.2")
    assert f.notes == "a | b" and f.owner == "ada@example.com" and f.internal


def test_releasing_internal_work_adds_no_changelog_entry():
    internal, f = product_parser.transform_add_feature(PRODUCT, NewFeature(wbs_prefix="1.2", name="Schema tests", internal=True))
    released = product_parser.transform_feature_status(internal, f.wbs, product_parser.FeatureStatus.released)
    assert releases.release_in_texts(internal, released, PRIOR + ROADMAP, f.wbs, today=TODAY) is None
    user, g = product_parser.transform_add_feature(PRODUCT, NewFeature(wbs_prefix="1.2", name="Export to PDF"))
    released = product_parser.transform_feature_status(user, g.wbs, product_parser.FeatureStatus.released)
    assert releases.release_in_texts(user, released, PRIOR + ROADMAP, g.wbs, today=TODAY) is not None


def test_internal_work_that_completes_an_initiative_is_still_recorded():
    internal = product_parser.transform_feature_audience(PRODUCT, "1.1.2", True)
    released = internal.replace("| 1.1.2 | Logout | Live", "| 1.1.2 | Logout | Released")
    r = releases.release_in_texts(internal, released, PRIOR + ROADMAP, "1.1.2", today=TODAY, headline="Sign-in is done.")
    assert r is not None and r.completes == ["Auth Push"]


def test_bugs_on_internal_features_are_hidden_from_contributors_unless_their_own():
    bug = lambda i, wbs, notes="": BugItem(id=i, title=f"b{i}", severity=BugSeverity.medium, status=BugStatus.open,  # noqa: E731
                                          notes=notes, wbs_ref=wbs)
    doc = BugDoc(raw_text="", active=[bug(1, "1.1.1"), bug(2, "1.1.2"), bug(3, "1.1.2", "(inbox abc)")], closed=[])
    active, _ = contributor.visible_bugs(doc, {"abc"}, {"1.1.2"})
    assert [b.id for b in active] == [1, 3]


def test_a_contributor_does_not_see_internal_features(client, program, hub_mode):  # noqa: F811
    as_user(client, "editor", "grace@example.com")
    assert client.patch("/p/alpha/api/features/1.1.1", json={"internal": True}).status_code == 200
    as_user(client, "contributor", ADA)
    page = client.get("/p/alpha/features").text
    assert "AlphaLogin" not in page
    as_user(client, "editor", "grace@example.com")
    staff = client.get("/p/alpha/features").text
    assert "AlphaLogin" in staff and 'data-internal="true"' in staff
