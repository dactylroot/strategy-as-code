"""Releasing a feature records the version in ABOUT.MD (app/releases.py): the tier of the day, one entry per day, a headline for minor and major."""
import pytest

from app import releases
from app.models import NewFeature
from app.parsers import about as about_parser
from app.parsers import product as product_parser

PRODUCT = """\
# P

## Features

### 1. Core

#### 1.1 Auth

| WBS | Feature | Status | Value | Effort | Notes |
| --- | ------- | ------ | ----- | ------ | ----- |
| 1.1.1 | Login | Released | 8 | 3 | n |
| 1.1.2 | Logout | Live | 5 | 2 | n |
| 1.1.3 | Reset | Idea | 5 | 2 | n |

#### 1.2 Reports

| WBS | Feature | Status | Value | Effort | Notes |
| --- | ------- | ------ | ----- | ------ | ----- |
| 1.2.1 | Export | Released | 5 | 2 | n |
"""
PRIOR = "# Changelog\n\n## 0.4.96 (2026-11-21)\n\n**Bug fixes**\n\n- fixed a thing\n"
ROADMAP = "\n# Roadmap\n\n## Initiatives\n\n### Auth Push (Minor)\n- 1.1.1\n- 1.1.2\n\n### Big Bet (Major)\n- 1.2.1\n- 1.1.3\n\n## Backlog\n- Mobile\n"
TODAY = "2026-12-03"


def product(text=PRODUCT):
    return product_parser._parse_text(text)


def release(about, wbs, text=PRODUCT, **kw):
    return releases.record_release(about, product(text), wbs, today=kw.pop("today", TODAY), **kw)


def test_a_release_with_no_initiative_is_a_patch_of_the_latest_version():
    r = release(PRIOR, "1.2.1")
    assert (r.version, r.tier, r.created) == ("0.4.97", "patch", True)
    entry = about_parser._parse_text(r.text).changelog[0]
    assert (entry.version, entry.date, entry.in_progress) == ("0.4.97", TODAY, False)
    assert [(g.label, g.items) for g in entry.groups] == [("1.2 Reports", ["Export"])]
    assert about_parser._parse_text(r.text).changelog[1].version == "0.4.96"


def test_the_first_release_of_a_project_is_0_1_0_and_creates_the_changelog_section():
    r = release("# Funnel\n\n## Initiatives\n\n## Backlog\n- x\n", "1.2.1")
    assert r.version == "0.1.0"
    assert r.text.startswith("# Funnel\n") and "# Changelog\n\n## 0.1.0 (2026-12-03)" in r.text
    assert release("", "1.2.1").text.startswith("# Changelog\n\n## 0.1.0")


def test_completing_a_minor_initiative_is_a_minor_release_and_needs_a_headline():
    about = PRIOR + ROADMAP
    with pytest.raises(releases.ReleaseError, match="minor.*Auth Push.*headline"):
        release(about, "1.1.1")
    r = release(about, "1.1.1", headline="Signing in and out now work together.", summary="Sign in with your work account")
    assert (r.version, r.tier, r.completes) == ("0.5.0", "minor", ["Auth Push"])
    entry = about_parser._parse_text(r.text).changelog[0]
    assert entry.headline == "Signing in and out now work together." and entry.completes == ["Auth Push"]
    assert entry.groups[0].items == ["Sign in with your work account"]


def test_a_major_initiative_wins_over_a_minor_one_and_resets_the_lower_numbers():
    both = PRODUCT.replace("| 1.1.3 | Reset | Idea", "| 1.1.3 | Reset | Released")
    r = release(PRIOR + ROADMAP, "1.1.3", text=both, headline="A new way to work.")
    assert (r.version, r.tier) == ("1.0.0", "major")
    assert set(r.completes) == {"Big Bet"}


def test_an_initiative_bumps_the_version_once():
    about = PRIOR + ROADMAP
    first = release(about, "1.1.1", headline="Signing in works.")
    again = release(first.text, "1.1.2", text=PRODUCT.replace("| 1.1.2 | Logout | Live", "| 1.1.2 | Logout | Released"), summary="Sign out")
    assert (again.version, again.tier, again.created, again.completes) == ("0.5.0", "minor", False, [])
    entry = about_parser._parse_text(again.text).changelog[0]
    assert entry.groups[0].items == ["Login", "Sign out"] and entry.completes == ["Auth Push"]
    assert again.text.count("## 0.5.0") == 1


def test_one_entry_per_day_a_second_release_the_same_day_does_not_bump_again():
    first = release(PRIOR, "1.2.1")
    second = release(first.text, "1.1.1")
    assert (second.version, second.created) == ("0.4.97", False)
    entry = about_parser._parse_text(second.text).changelog[0]
    assert sorted(g.label for g in entry.groups) == ["1.1 Auth", "1.2 Reports"]
    assert [e.version for e in about_parser._parse_text(second.text).changelog] == ["0.4.97", "0.4.96"]


def test_a_later_release_the_same_day_can_raise_a_patch_to_a_minor_but_never_lower_it():
    roadmap = "\n# Roadmap\n\n## Initiatives\n\n### Auth Push (Minor)\n- 1.1.1\n- 1.1.2\n- 1.1.3\n"
    patch = release(PRIOR + roadmap, "1.2.1")
    assert patch.version == "0.4.97"
    with pytest.raises(releases.ReleaseError, match="headline"):
        release(patch.text, "1.1.1", tier="minor")
    raised = release(patch.text, "1.1.1", tier="minor", headline="Accounts got easier.")
    assert (raised.version, raised.tier, raised.created) == ("0.5.0", "minor", False)
    more = PRODUCT.replace("| 1.1.3 | Reset | Idea", "| 1.1.3 | Reset | Released") + "| 1.2.2 | Import | Idea | 5 | 2 | n |\n"
    assert release(raised.text, "1.1.3", text=more).version == "0.5.0"


def test_a_new_day_starts_a_new_entry_from_the_previous_days_version():
    day1 = release(PRIOR, "1.2.1")
    day2 = release(day1.text, "1.1.1", today="2026-12-04")
    assert (day2.version, day2.created) == ("0.4.98", True)
    assert [e.version for e in about_parser._parse_text(day2.text).changelog] == ["0.4.98", "0.4.97", "0.4.96"]


def test_an_in_progress_entry_keeps_its_version_and_takes_the_release():
    about = "# Changelog\n\n## 0.6.0 (in progress)\n\n**1.2 Reports**\n\n- Existing\n\n## 0.5.0 (2026-11-30)\n\n**Bug fixes**\n\n- x\n"
    r = release(about, "1.2.1")
    assert (r.version, r.created) == ("0.6.0", False)
    entry = about_parser._parse_text(r.text).changelog[0]
    assert entry.in_progress and entry.groups[0].items == ["Existing", "Export"]


def test_a_minor_or_major_flag_needs_a_headline_too():
    with pytest.raises(releases.ReleaseError, match="major"):
        release(PRIOR, "1.2.1", tier="major")
    assert release(PRIOR, "1.2.1", tier="major", headline="Everything changed.").version == "1.0.0"
    with pytest.raises(releases.ReleaseError, match="tier"):
        release(PRIOR, "1.2.1", tier="huge")


def test_declined_members_do_not_hold_an_initiative_open():
    p = PRODUCT.replace("| 1.1.2 | Logout | Live", "| 1.1.2 | Logout | Declined")
    r = release(PRIOR + ROADMAP, "1.1.1", text=p, headline="Sign in.")
    assert r.completes == ["Auth Push"]


def test_a_member_in_another_project_keeps_its_initiative_open():
    about = PRIOR + "\n# Roadmap\n\n## Initiatives\n\n### Cross (Minor)\n- 1.1.1\n- other:2.1.1\n"
    r = release(about, "1.1.1")
    assert (r.version, r.completes) == ("0.4.97", [])


def test_releasing_a_row_that_was_already_released_records_nothing():
    assert releases.release_in_texts(PRODUCT, PRODUCT, PRIOR, "1.1.1") is None
    changed = PRODUCT.replace("| 1.1.2 | Logout | Live", "| 1.1.2 | Logout | Released")
    r = releases.release_in_texts(PRODUCT, changed, PRIOR, "1.1.2", today=TODAY)
    assert r is not None and r.version == "0.4.97"


def test_other_sections_of_the_file_are_left_alone():
    about = "# Funnel\n\nIntro.\n\n## What you can do today\n- a\n\n" + PRIOR + ROADMAP
    r = release(about, "1.2.1")
    assert r.text.startswith("# Funnel\n\nIntro.\n\n## What you can do today\n- a\n\n# Changelog\n\n## 0.4.97")
    assert r.text.endswith("## Backlog\n- Mobile\n")
    assert about_parser._parse_text(r.text).initiatives[0].name == "Auth Push"


def test_a_product_with_all_its_scope_done_becomes_1_0_0():
    p = PRODUCT.replace("| 1.1.2 | Logout | Live", "| 1.1.2 | Logout | Released").replace("| 1.1.3 | Reset | Idea", "| 1.1.3 | Reset | Released")
    with pytest.raises(releases.ReleaseError, match="headline"):
        release(PRIOR, "1.1.3", text=p)
    assert release(PRIOR, "1.1.3", text=p, headline="Everything promised is here.").version == "1.0.0"


def test_declining_the_last_open_member_records_the_initiative_completion():
    declined = product_parser.transform_decline_feature(PRODUCT, "1.1.3", "Not needed", TODAY)
    about = PRIOR + ROADMAP
    with pytest.raises(releases.ReleaseError, match="headline"):
        releases.decline_in_texts(declined, about, "1.1.3", today=TODAY)
    r = releases.decline_in_texts(declined, about, "1.1.3", today=TODAY, headline="Exports are done.")
    assert (r.version, r.tier, r.completes) == ("1.0.0", "major", ["Big Bet"])
    entry = about_parser._parse_text(r.text).changelog[0]
    assert entry.headline == "Exports are done." and entry.completes == ["Big Bet"] and entry.groups == []   # no bullet for the declined row


def test_a_decline_that_completes_nothing_records_nothing():
    text = product_parser.transform_add_feature(PRODUCT, NewFeature(wbs_prefix="1.2", name="Print"))[0]
    declined = product_parser.transform_decline_feature(text, "1.2.2", "Not needed", TODAY)
    assert releases.decline_in_texts(declined, PRIOR + ROADMAP, "1.2.2", today=TODAY) is None


def test_a_second_headline_the_same_day_joins_the_first():
    first = release(PRIOR + ROADMAP, "1.1.1", headline="Signing in works.")
    both = PRODUCT.replace("| 1.1.3 | Reset | Idea", "| 1.1.3 | Reset | Released")
    second = release(first.text, "1.1.3", text=both, headline="Exports are done.")
    assert about_parser._parse_text(second.text).changelog[0].headline == "Signing in works. Exports are done."
    again = release(second.text, "1.1.3", text=both, headline="Exports are done.")
    assert about_parser._parse_text(again.text).changelog[0].headline == "Signing in works. Exports are done."


def test_record_completion_records_initiatives_completed_without_a_release():
    about = PRIOR + "\n# Roadmap\n\n## Initiatives\n\n### Auth Push (Minor)\n- 1.1.1\n- 1.1.2\n\n### Big Bet (Major)\n- 1.1.3\n"
    assert releases.unrecorded_complete(about_parser._parse_text(about), product()) == [("Auth Push", "minor")]
    with pytest.raises(releases.ReleaseError, match="headline"):
        releases.record_completion(about, product(), today=TODAY)
    r = releases.record_completion(about, product(), today=TODAY, headline="Signing in works.")
    assert (r.version, r.tier, r.completes) == ("0.5.0", "minor", ["Auth Push"])
    assert about_parser._parse_text(r.text).changelog[0].groups == []
    assert releases.record_completion(r.text, product(), today=TODAY) is None          # recorded once
    with pytest.raises(releases.ReleaseError, match="not complete"):
        releases.record_completion(about, product(), ["Big Bet"], today=TODAY, headline="x")
    with pytest.raises(releases.ReleaseError, match="already recorded"):
        releases.record_completion(r.text, product(), ["auth push"], today=TODAY, headline="x")


def test_completion_note_names_the_command():
    about = PRIOR + "\n# Roadmap\n\n## Initiatives\n\n### Auth Push (Minor)\n- 1.1.1\n- 1.1.2\n"
    note = releases.completion_note(about, PRODUCT, ["Auth Push"])
    assert note.startswith("Auth Push is complete but not recorded") and 'strategy initiative complete "Auth Push"' in note
    assert releases.completion_note(about, PRODUCT, ["Other"]) is None
