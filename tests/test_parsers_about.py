from app.parsers import about as parser
from app.models import RoadmapUpdate, InitiativeUpdate


MINIMAL_ABOUT = """\
# Changelog

## 0.2.0 (in progress)

**1.1 Auth**
- Login form
- Session cookies

**Bug fixes**
- Fixed crash on startup

## 0.1.0

**1.1 Auth**
- Initial setup

# Roadmap

## Initiatives

### Reporting Push (Minor)
- 1.3.1

## Backlog
- Dark mode
- Mobile app
"""

INITIATIVES_ABOUT = """\
# Changelog

## 0.1.0

**1.1 Auth**
- Initial setup

# Roadmap

## Initiatives

### Dashboard Revamp (Minor)
- 1.2.1

### Reporting Push (Major)
- 1.3.1

## Backlog
- Future items
"""

NO_INITIATIVES_ABOUT = """\
# Changelog

## 0.1.0

**1.1 Auth**
- Initial setup

# Roadmap

## Backlog
- Future items
"""


class TestParseText:
    def test_changelog_count(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        assert len(doc.changelog) == 2

    def test_in_progress_flag(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        assert doc.changelog[0].in_progress is True
        assert doc.changelog[0].version == "0.2.0"

    def test_completed_entry_not_in_progress(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        assert doc.changelog[1].in_progress is False
        assert doc.changelog[1].version == "0.1.0"

    def test_changelog_groups_parsed(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        entry = doc.changelog[0]
        assert len(entry.groups) == 1
        group = entry.groups[0]
        assert group.label == "1.1 Auth"
        assert "Login form" in group.items

    def test_bug_fixes_separated(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        entry = doc.changelog[0]
        assert "Fixed crash on startup" in entry.bug_fixes
        assert not any(g.label.lower() == "bug fixes" for g in entry.groups)

    def test_roadmap_sections(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        names = [s.name for s in doc.roadmap]
        assert "Backlog" in names

    def test_roadmap_backlog_items(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        sec = doc.roadmap_section("Backlog")
        assert "Dark mode" in sec.items

    def test_initiatives_parsed(self):
        doc = parser._parse_text(MINIMAL_ABOUT)
        assert len(doc.initiatives) == 1
        assert doc.initiatives[0].name == "Reporting Push"
        assert doc.initiatives[0].kind == "minor"
        assert doc.initiatives[0].items == ["1.3.1"]


class TestParseInitiatives:
    def test_single_initiative(self):
        body = "### Reporting Push (Minor)\n- 1.3.1\n"
        initiatives = parser._parse_initiatives(body)
        assert len(initiatives) == 1
        assert initiatives[0].name == "Reporting Push"
        assert initiatives[0].kind == "minor"
        assert initiatives[0].items == ["1.3.1"]

    def test_multiple_initiatives(self):
        doc = parser._parse_text(INITIATIVES_ABOUT)
        assert len(doc.initiatives) == 2
        assert doc.initiatives[0].name == "Dashboard Revamp"
        assert doc.initiatives[1].name == "Reporting Push"

    def test_major_kind_parsed(self):
        doc = parser._parse_text(INITIATIVES_ABOUT)
        major = next(i for i in doc.initiatives if i.name == "Reporting Push")
        assert major.kind == "major"
        assert major.items == ["1.3.1"]

    def test_defaults_to_minor_without_tag(self):
        body = "### Untagged Initiative\n- 1.9.9\n"
        initiatives = parser._parse_initiatives(body)
        assert initiatives[0].kind == "minor"


class TestTransformUpdateRoadmap:
    def test_updates_backlog(self):
        update = RoadmapUpdate(backlog=["Item A", "Item B"])
        result = parser.transform_update_roadmap(MINIMAL_ABOUT, update)
        doc = parser._parse_text(result)
        sec = doc.roadmap_section("Backlog")
        assert "Item A" in sec.items
        assert "Item B" in sec.items

    def test_clears_section(self):
        update = RoadmapUpdate(backlog=[])
        result = parser.transform_update_roadmap(MINIMAL_ABOUT, update)
        doc = parser._parse_text(result)
        sec = doc.roadmap_section("Backlog")
        assert sec.items == []


class TestTransformUpdateInitiatives:
    def test_replaces_existing_initiatives(self):
        update = [InitiativeUpdate(name="New Push", kind="major", wbs=["1.9.1"])]
        result = parser.transform_update_initiatives(INITIATIVES_ABOUT, update)
        doc = parser._parse_text(result)
        assert len(doc.initiatives) == 1
        assert doc.initiatives[0].name == "New Push"
        assert doc.initiatives[0].kind == "major"
        assert "Dashboard Revamp" not in [i.name for i in doc.initiatives]

    def test_writes_major_minor_tags(self):
        update = [
            InitiativeUpdate(name="A", kind="major", wbs=["1.1.1"]),
            InitiativeUpdate(name="B", kind="minor", wbs=["1.1.2"]),
        ]
        result = parser.transform_update_initiatives(MINIMAL_ABOUT, update)
        assert "### A (Major)" in result
        assert "### B (Minor)" in result

    def test_inserts_section_when_missing(self):
        update = [InitiativeUpdate(name="First One", kind="minor", wbs=["1.1.1"])]
        result = parser.transform_update_initiatives(NO_INITIATIVES_ABOUT, update)
        doc = parser._parse_text(result)
        assert len(doc.initiatives) == 1
        assert doc.initiatives[0].name == "First One"
        # Backlog content must survive the insertion
        bl = doc.roadmap_section("Backlog")
        assert bl and "Future items" in bl.items

    def test_preserves_backlog(self):
        update = [InitiativeUpdate(name="X", kind="minor", wbs=[])]
        result = parser.transform_update_initiatives(INITIATIVES_ABOUT, update)
        doc = parser._parse_text(result)
        bl = doc.roadmap_section("Backlog")
        assert bl and "Future items" in bl.items




BARE_ABOUT = """# About Something

Intro prose.

## Initiatives

### Alpha (Major)
- 1.1.1
- 1.1.2

### Beta (Minor)
- 2.1.1

## Backlog
- 3.1.1 Later
"""


class TestNoRoadmapHeading:
    """A file with `## Initiatives` and `## Backlog` straight under its title (Account Insights) reads and rewrites like one with `# Roadmap`."""

    def test_reads_initiatives_and_backlog(self):
        doc = parser._parse_text(BARE_ABOUT)
        assert [(i.name, i.kind, i.items) for i in doc.initiatives] == [
            ("Alpha", "major", ["1.1.1", "1.1.2"]), ("Beta", "minor", ["2.1.1"])]
        assert doc.roadmap_section("Backlog").items == ["3.1.1 Later"]
        assert doc.roadmap_section("Initiatives") is None

    def test_add_keeps_the_other_initiatives(self):
        out = parser.transform_add_to_initiative(BARE_ABOUT, "Gamma", "minor", ["4.1.1"])
        doc = parser._parse_text(out)
        assert [i.name for i in doc.initiatives] == ["Alpha", "Beta", "Gamma"]
        out = parser.transform_add_to_initiative(out, "Gamma", "minor", ["4.1.2"])
        assert parser._parse_text(out).initiatives[2].items == ["4.1.1", "4.1.2"]
        assert "3.1.1 Later" in out

    def test_remove_keeps_the_other_initiatives(self):
        out = parser.transform_remove_from_initiative(BARE_ABOUT, "Alpha", "1.1.2")
        assert [(i.name, i.items) for i in parser._parse_text(out).initiatives] == [("Alpha", ["1.1.1"]), ("Beta", ["2.1.1"])]

    def test_refuses_to_rewrite_initiatives_it_cannot_read(self, monkeypatch):
        import pytest
        monkeypatch.setattr(parser, "_parse_initiatives", lambda body: [])
        with pytest.raises(ValueError, match="could not be read"):
            parser.transform_add_to_initiative(BARE_ABOUT, "Gamma", "minor", ["4.1.1"])
        with pytest.raises(ValueError, match="could not be read"):
            parser.transform_remove_from_initiative(BARE_ABOUT, "Alpha", "1.1.1")


def test_rewrite_wbs_refs_only_touches_initiative_items():
    text = ("# Roadmap\n\n## Initiatives\n\n### A (Major)\n- 1.2.2\n- prog:1.2.2\n- 1.2.20\n\n"
            "## Backlog\n- 1.2.2 later\n")
    out = parser.transform_rewrite_wbs_refs(text, "1.2.2", "3.1.1")
    assert "- 3.1.1\n- prog:1.2.2\n- 1.2.20\n" in out
    assert "- 1.2.2 later" in out
    assert parser.transform_rewrite_wbs_refs("# x\n", "1.2.2", "3.1.1") == "# x\n"


def test_parse_missing_file_is_empty(tmp_path):
    # A project with only PRODUCT.MD and BUGS.MD (Funnel) has no ABOUT.MD; its dashboard must still load.
    doc = parser.parse(tmp_path / "ABOUT.MD")
    assert doc.changelog == [] and doc.roadmap == []


def test_an_entry_reads_its_date_headline_and_the_initiatives_it_completed():
    text = ("# Changelog\n\n## 0.5.0 (2026-12-03)\n\nReports are now one click away.\n\n<!-- completes: Reporting Push; Other Push -->\n\n"
            "**1.2 Reports**\n\n- Export\n\n## 0.4.0 (in progress)\n\n**1.1 Auth**\n\n- Login\n")
    entries = parser._parse_text(text).changelog
    assert (entries[0].version, entries[0].date, entries[0].in_progress) == ("0.5.0", "2026-12-03", False)
    assert entries[0].headline == "Reports are now one click away."
    assert entries[0].completes == ["Reporting Push", "Other Push"]
    assert [(g.label, g.items) for g in entries[0].groups] == [("1.2 Reports", ["Export"])]
    assert (entries[1].version, entries[1].date, entries[1].headline, entries[1].completes) == ("0.4.0", "", "", [])
