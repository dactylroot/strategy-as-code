from __future__ import annotations
from enum import Enum
from typing import Literal
from pydantic import AliasChoices, BaseModel, Field, computed_field


class FeatureStatus(str, Enum):
    gap        = "Gap"
    idea       = "Idea"
    planned    = "Planned"    # backward-compat alias for In-Progress
    in_progress = "In-Progress"
    live       = "Live"
    released   = "Released"
    declined   = "Declined"   # retired: nothing to build; kept for the record, out of every progress count


class Feature(BaseModel):
    wbs: str
    name: str
    status: FeatureStatus
    value: int | None = None
    effort: int | None = None
    notes: str = ""
    flagged: bool = False
    owner: str | None = None
    uat_confirmed: bool = False
    internal: bool = False          # Audience column `internal`: technical work hidden from contributors and the changelog
    created_at: str | None = None   # ISO date - stamped once when the row is first added
    last_updated: str | None = None  # ISO date - bumped on every field-level edit

    @computed_field
    @property
    def priority_score(self) -> float | None:
        """Value/Effort each stay blank on disk until a user explicitly sets
        them - this only fills in a middle value of 5 for whichever one is
        blank at calculation time, so a lone Value or a lone Effort still
        produces a comparable score."""
        if self.value is None and self.effort is None:
            return None
        value = self.value if self.value is not None else 5
        effort = self.effort if self.effort is not None else 5
        if effort == 0:
            return None
        return value / effort

    @computed_field
    @property
    def stage(self) -> str:
        """Display-time lifecycle stage. Scored is never stored - a Gap or
        Idea reads as Scored once it has a Value score. Effort defaults to 5
        for priority scoring if not explicitly set, so Value alone is enough
        to move a feature out of Ideas; Notes alone are not."""
        if self.status not in (FeatureStatus.gap, FeatureStatus.idea):
            return self.status.value
        if self.value is not None:
            return "Scored"
        return self.status.value


class WBSSubArea(BaseModel):
    wbs_prefix: str
    title: str
    features: list[Feature] = []

    @computed_field
    @property
    def completion_pct(self) -> float:
        active = [f for f in self.features if f.status != FeatureStatus.declined]
        if not active:
            return 0.0
        return sum(1 for f in active if f.status in (FeatureStatus.live, FeatureStatus.released)) / len(active)

    @computed_field
    @property
    def live_count(self) -> int:
        return sum(1 for f in self.features if f.status == FeatureStatus.live)

    @computed_field
    @property
    def planned_count(self) -> int:
        return sum(1 for f in self.features if f.status in (FeatureStatus.planned, FeatureStatus.in_progress))

    @computed_field
    @property
    def gap_count(self) -> int:
        return sum(1 for f in self.features if f.status in (FeatureStatus.gap, FeatureStatus.idea))


class WBSArea(BaseModel):
    number: int
    title: str
    sub_areas: list[WBSSubArea] = []

    @computed_field
    @property
    def all_features(self) -> list[Feature]:
        return [f for sa in self.sub_areas for f in sa.features]

    @computed_field
    @property
    def completion_pct(self) -> float:
        features = [f for f in self.all_features if f.status != FeatureStatus.declined]
        if not features:
            return 0.0
        return sum(1 for f in features if f.status in (FeatureStatus.live, FeatureStatus.released)) / len(features)

    @computed_field
    @property
    def live_count(self) -> int:
        return sum(1 for f in self.all_features if f.status == FeatureStatus.live)

    @computed_field
    @property
    def planned_count(self) -> int:
        return sum(1 for f in self.all_features if f.status in (FeatureStatus.planned, FeatureStatus.in_progress))

    @computed_field
    @property
    def gap_count(self) -> int:
        return sum(1 for f in self.all_features if f.status in (FeatureStatus.gap, FeatureStatus.idea))


class ScopeItem(BaseModel):
    text: str
    complete: bool = False
    wbs: str | None = None      # the sub-area this item summarises: a trailing "(WBS 1.2)" in the file


class ScopeGroup(BaseModel):
    title: str
    items: list[ScopeItem] = []


class UserPersona(BaseModel):
    name: str
    description: str


class ProductDoc(BaseModel):
    raw_text: str
    title: str = ""
    summary: str = ""
    users: list[UserPersona] = []
    users_md: str = ""          # raw markdown for ## Users section
    scope_groups: list[ScopeGroup] = []
    scope_md: str = ""          # raw markdown for ## Product Scope section
    workflows_md: str = ""      # raw markdown for ## Core Workflows section
    wbs_areas: list[WBSArea] = []
    gaps_md: str = ""

    @computed_field
    @property
    def all_features(self) -> list[Feature]:
        return [f for area in self.wbs_areas for f in area.all_features]

    @computed_field
    @property
    def total_features(self) -> int:
        return sum(1 for f in self.all_features if f.status != FeatureStatus.declined)

    @computed_field
    @property
    def live_count(self) -> int:
        return sum(1 for f in self.all_features if f.status == FeatureStatus.live)

    @computed_field
    @property
    def planned_count(self) -> int:
        return sum(1 for f in self.all_features if f.status in (FeatureStatus.planned, FeatureStatus.in_progress))

    @computed_field
    @property
    def gap_count(self) -> int:
        return sum(1 for f in self.all_features if f.status in (FeatureStatus.gap, FeatureStatus.idea))

    @computed_field
    @property
    def overall_completion_pct(self) -> float:
        if self.total_features == 0:
            return 0.0
        return sum(1 for f in self.all_features if f.status in (FeatureStatus.live, FeatureStatus.released)) / self.total_features


class ChangelogGroup(BaseModel):
    label: str
    items: list[str] = []


class ChangelogEntry(BaseModel):
    version: str
    in_progress: bool = False
    date: str = ""                  # the (YYYY-MM-DD) in the heading; empty for an in-progress entry
    headline: str = ""              # what changed for users: the prose before the first group; a minor or major release carries one
    completes: list[str] = []       # initiatives this release completed (recorded in a comment, so each bumps the version once)
    groups: list[ChangelogGroup] = []
    bug_fixes: list[str] = []


class Initiative(BaseModel):
    name: str
    kind: Literal["major", "minor"] = "minor"
    items: list[str] = []   # feature WBS codes


class RoadmapSection(BaseModel):
    name: str
    items: list[str] = []


class AboutDoc(BaseModel):
    raw_text: str
    changelog: list[ChangelogEntry] = []
    roadmap: list[RoadmapSection] = []
    initiatives: list[Initiative] = []

    def roadmap_section(self, name: str) -> RoadmapSection | None:
        for s in self.roadmap:
            if s.name == name:
                return s
        return None


# ── Bug tracking ──────────────────────────────────────────────────────────────

class BugSeverity(str, Enum):
    critical = "Critical"
    high     = "High"
    medium   = "Medium"
    low      = "Low"


class BugStatus(str, Enum):
    open        = "Open"
    investigating = "Investigating"
    resolved    = "Resolved"   # code-level fix landed; stays active for UAT


class BugItem(BaseModel):
    id: int
    title: str
    severity: BugSeverity = BugSeverity.medium
    status: BugStatus = BugStatus.open
    notes: str = ""
    wbs_ref: str | None = None
    fix_version: str | None = None
    owner: str | None = None
    uat_confirmed: bool = False
    issue: str | None = Field(None, validation_alias=AliasChoices("issue", "gh_issue"))  # forge issue number, e.g. "42" - one-way mirror, never read back
    created_at: str | None = None   # ISO date - stamped once when the bug is first filed
    last_updated: str | None = None  # ISO date - bumped on every field-level edit

    @property
    def gh_issue(self) -> str | None:
        """The field's old name."""
        return self.issue


class ClosedBug(BaseModel):
    id: int
    title: str
    notes: str = ""
    resolved_in: str = ""
    issue: str | None = Field(None, validation_alias=AliasChoices("issue", "gh_issue"))
    created_at: str | None = None
    last_updated: str | None = None

    @property
    def gh_issue(self) -> str | None:
        """The field's old name."""
        return self.issue


class BugDoc(BaseModel):
    raw_text: str
    active: list[BugItem] = []
    closed: list[ClosedBug] = []


class BugCreate(BaseModel):
    title: str
    severity: BugSeverity = BugSeverity.medium
    notes: str = ""
    wbs_ref: str | None = None
    owner: str | None = None


class BugUpdate(BaseModel):
    title: str | None = None
    severity: BugSeverity | None = None
    status: BugStatus | None = None
    notes: str | None = None
    fix_version: str | None = None
    owner: str | None = None
    uat_confirmed: bool | None = None


# API request/response models

class FeatureStatusUpdate(BaseModel):
    status: FeatureStatus


class FeatureUpdate(BaseModel):
    name: str | None = None
    status: FeatureStatus | None = None
    value: int | None = None
    effort: int | None = None
    notes: str | None = None
    flagged: bool | None = None
    owner: str | None = None
    uat_confirmed: bool | None = None
    internal: bool | None = None
    # With status Released: the changelog entry this release adds to ABOUT.MD (see app/releases.py)
    release_summary: str | None = None       # what the feature means for users (default: its name)
    release_headline: str | None = None      # what changed for users: required when the release is minor or major
    release_tier: Literal["minor", "major"] | None = None
    no_changelog: bool = False               # an internal change: no entry, no version


class ProgramTarget(BaseModel):
    project: str
    wbs: str


class ProgramFeatureAction(BaseModel):
    targets: list[ProgramTarget]
    status: FeatureStatus | None = None
    owner: str | None = None
    flagged: bool | None = None
    release_headline: str | None = None      # with status Released: what changed for users (a minor or major release needs one)


class NewFeature(BaseModel):
    wbs_prefix: str
    name: str
    status: FeatureStatus = FeatureStatus.idea
    owner: str | None = None
    value: int | None = None
    effort: int | None = None
    notes: str = ""
    internal: bool = False


class RoadmapUpdate(BaseModel):
    backlog: list[str]


class InitiativeUpdate(BaseModel):
    name: str
    kind: Literal["major", "minor"] = "minor"
    wbs: list[str] = []


class RoadmapFeaturesUpdate(BaseModel):
    """Feature-level roadmap save: initiative membership + freeform items.

    Backlog WBS membership isn't sent - it's derived server-side from feature
    status and (non-)initiative membership, not a persisted assignment."""
    initiatives: list[InitiativeUpdate] = []
    freeform_backlog: list[str] = []


