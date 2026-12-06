"""Versions follow from releasing features: the ABOUT.MD changelog is the ledger.

Releasing a feature (status Released, the human UAT step) adds it to today's changelog entry in the project's ABOUT.MD, in the same planning
commit as the status change. The entry's version is computed, never typed:

  - the base is the newest entry before today's (no entry yet: the first release is 0.1.0);
  - the tier of the day is the highest of: patch (RELEASE + 1), minor (an initiative tagged Minor was completed by a release today),
    major (a Major initiative was completed), or a tier the caller asked for;
  - every release on the same day lands in one entry, so releasing twenty rows is one bump, and a later release the same day can only raise
    the tier (patch -> minor), never lower it.

A minor or major release must say why in the entry's headline (what changed for users). The entry also records, in a comment, the initiatives it
completed, so an initiative bumps the version once. A project with an in-progress entry (`## 0.5.0 (in progress)`) keeps that version and the
release is added to it.

The entry is user-facing text: its bullets are the summary given with the release (or the feature's name), under the feature's WBS sub-area.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date as _date

from .models import AboutDoc, ChangelogEntry, FeatureStatus, ProductDoc
from .parsers import about as about_parser
from .parsers import product as product_parser

TIER_RANK = {"patch": 0, "minor": 1, "major": 2}
_DONE = (FeatureStatus.live, FeatureStatus.released)
_COMPLETES = re.compile(r"<!--\s*completes:\s*(.*?)\s*-->", re.DOTALL)


class ReleaseError(ValueError):
    """The release cannot be recorded as asked (a minor or major release without a headline)."""


@dataclass
class ReleaseResult:
    text: str                         # the new ABOUT.MD
    version: str
    tier: str                         # patch, minor or major
    completes: list[str] = field(default_factory=list)    # initiatives this release completed
    created: bool = True              # a new entry, rather than today's (or the in-progress one) extended


def parse_version(version: str) -> tuple[int, int, int] | None:
    m = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?", (version or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


def bump(base: tuple[int, int, int] | None, tier: str) -> str:
    if base is None:
        return "0.1.0"
    major, minor, release = base
    if tier == "major":
        return f"{major + 1}.0.0"
    if tier == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{release + 1}"


def tier_of(version: str, base: tuple[int, int, int] | None) -> str:
    """Which tier turned `base` into `version`."""
    now = parse_version(version)
    if base is None or now is None:
        return "minor" if base is None else "patch"
    if now[0] > base[0]:
        return "major"
    if now[1] > base[1]:
        return "minor"
    return "patch"


def _features(product: ProductDoc):
    return {f.wbs: (f, sa, area) for area in product.wbs_areas for sa in area.sub_areas for f in sa.features}


def unrecorded_complete(about: AboutDoc, product: ProductDoc) -> list[tuple[str, str]]:
    """(name, tier) of every initiative that is complete (every non-declined feature Live or Released) and that no changelog entry has
    recorded as completed yet. A member in another project (`other:1.1.1`) is not known here, so its initiative is not complete."""
    recorded = {about_parser.normalize_name(name) for entry in about.changelog for name in entry.completes}
    features = _features(product)
    out = []
    for ini in about.initiatives:
        if about_parser.normalize_name(ini.name) in recorded:
            continue
        active = [w for w in ini.items if not (w in features and features[w][0].status == FeatureStatus.declined)]
        if active and all(w in features and features[w][0].status in _DONE for w in active):
            out.append((ini.name, "major" if ini.kind == "major" else "minor"))
    return out


def completed_by(about: AboutDoc, product: ProductDoc, wbs: str) -> list[tuple[str, str]]:
    """The unrecorded complete initiatives (see unrecorded_complete) that list `wbs`."""
    listing = {i.name for i in about.initiatives if wbs in i.items}
    return [(n, t) for n, t in unrecorded_complete(about, product) if n in listing]


def _entry_date(entry: ChangelogEntry) -> str:
    return entry.date or ""


def _render(version: str, date: str, headline: str, completes: list[str], groups: list[tuple[str, list[str]]],
            bug_fixes: list[str], in_progress: bool) -> str:
    out = [f"## {version} ({'in progress' if in_progress else date})", ""]
    if headline:
        out += [headline, ""]
    if completes:
        out += [f"<!-- completes: {'; '.join(completes)} -->", ""]
    for label, items in groups:
        out += [f"**{label}**", ""] + [f"- {i}" for i in items] + [""]
    if bug_fixes:
        out += ["**Bug fixes**", ""] + [f"- {i}" for i in bug_fixes] + [""]
    return "\n".join(out).rstrip("\n") + "\n"


_HEADING = re.compile(r"^# Changelog[ \t]*$", re.MULTILINE)
_H1 = re.compile(r"^# ", re.MULTILINE)
_H2 = re.compile(r"^## ", re.MULTILINE)


def _place(text: str, entry_text: str, replace_newest: bool) -> str:
    """Put `entry_text` at the top of the changelog (or in place of its newest entry); create the `# Changelog` section when missing."""
    m = _HEADING.search(text)
    if not m:
        sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        return f"{text}{sep}# Changelog\n\n{entry_text}"
    body_start = m.end()
    nxt = _H1.search(text, body_start)
    end = nxt.start() if nxt else len(text)
    section = text[body_start:end]
    starts = [h.start() for h in _H2.finditer(section)]
    preamble = section[:starts[0]] if starts else section
    blocks = [section[a:b].strip("\n") + "\n" for a, b in zip(starts, starts[1:] + [len(section)])]
    if replace_newest and blocks:
        blocks[0] = entry_text
    else:
        blocks.insert(0, entry_text)
    pre = preamble.strip("\n")
    new_section = "\n\n" + (pre + "\n\n" if pre else "") + "\n".join(blocks)
    return text[:body_start] + new_section + ("\n" if nxt else "") + text[end:]


def record_release(about_text: str, product: ProductDoc, wbs: str, *, today: str | None = None, summary: str | None = None,
                   headline: str | None = None, tier: str | None = None) -> ReleaseResult:
    """ABOUT.MD text with feature `wbs` (already Released in `product`) added to today's release entry.

    `summary` is the user-facing sentence for the feature (default: its name); `headline` says what changed for users and is required when the
    release is minor or major; `tier` raises the tier of the day (never lowers it)."""
    about = about_parser._parse_text(about_text)
    known = _features(product)
    if wbs not in known:
        raise ReleaseError(f"feature {wbs} is not in the product")
    feature, sub_area, _area = known[wbs]
    label = f"{sub_area.wbs_prefix} {sub_area.title}".strip()
    item = None if feature.status == FeatureStatus.declined else (label, (summary or feature.name).strip())
    # a decline that completes an initiative records the completion, not the feature
    return _record(about_text, about, product, completed_by(about, product, wbs), item, today=today, headline=headline, tier=tier)


def record_completion(about_text: str, product: ProductDoc, names: list[str] | None = None, *, today: str | None = None,
                      headline: str | None = None, tier: str | None = None) -> ReleaseResult | None:
    """ABOUT.MD text with today's release entry recording initiatives that became complete without a release or decline (their last open
    member left them, or they listed features already done). `names` limits it to those initiatives and makes each one required: a name
    that is unknown, not complete or already recorded is an error. None when nothing (of `names`) is complete and unrecorded."""
    about = about_parser._parse_text(about_text)
    pending = unrecorded_complete(about, product)
    if names is not None:
        same = about_parser.normalize_name
        by_name = {same(n): (n, t) for n, t in pending}
        for name in names:
            if same(name) in by_name:
                continue
            ini = next((i for i in about.initiatives if same(i.name) == same(name)), None)
            if ini is None:
                raise ReleaseError(f"no initiative named {name!r} in ABOUT.MD")
            if any(same(n) == same(ini.name) for e in about.changelog for n in e.completes):
                raise ReleaseError(f"initiative {ini.name!r} is already recorded as complete in the changelog")
            raise ReleaseError(f"initiative {ini.name!r} is not complete: every feature it lists that is not Declined must be Live or Released")
        pending = [by_name[same(n)] for n in dict.fromkeys(names)]
    if not pending:
        return None
    return _record(about_text, about, product, pending, None, today=today, headline=headline, tier=tier)


def completion_note(about_text: str, product_text: str, names: list[str] | None = None) -> str | None:
    """A reminder when an initiative (of `names`, or any) is complete but no changelog entry records it, else None."""
    about = about_parser._parse_text(about_text)
    same = about_parser.normalize_name
    wanted = None if names is None else {same(n) for n in names}
    open_ = [n for n, _ in unrecorded_complete(about, product_parser._parse_text(product_text)) if wanted is None or same(n) in wanted]
    if not open_:
        return None
    quoted = ", ".join(open_)
    return (f"{quoted} {'is' if len(open_) == 1 else 'are'} complete but not recorded in the changelog: "
            f"strategy initiative complete \"{open_[0]}\" --headline \"what changed for users\"")


def _record(about_text: str, about: AboutDoc, product: ProductDoc, completes: list[tuple[str, str]], item: tuple[str, str] | None, *,
            today: str | None, headline: str | None, tier: str | None) -> ReleaseResult:
    """Today's entry with `item` ((sub-area label, bullet), or None for no bullet) and the initiatives in `completes` recorded."""
    today = today or os.environ.get("STRATEGY_TODAY") or _date.today().isoformat()
    if tier is not None and tier not in TIER_RANK:
        raise ReleaseError(f"unknown release tier {tier!r}: use patch, minor or major")

    newest = about.changelog[0] if about.changelog else None
    if newest is not None and newest.in_progress:
        version, base, existing, in_progress, extends = newest.version, None, newest, True, True
        tier_now = "patch"
    else:
        extends = newest is not None and _entry_date(newest) == today
        existing = newest if extends else None
        in_progress = False
        prior = about.changelog[1:] if extends else about.changelog
        base = parse_version(prior[0].version) if prior else None
        tier_now = tier_of(existing.version, base) if existing else "patch"
        version = ""

    event_tier = "major" if any(t == "major" for _, t in completes) else "minor" if completes else "patch"
    final = max([tier_now, event_tier, tier or "patch"], key=TIER_RANK.__getitem__)
    if not in_progress:
        version = bump(base, final)
        if product.overall_completion_pct >= 1.0 and (base is None or base[0] < 1):
            version, final = "1.0.0", "major"
        elif base is None:
            final = "minor"
    new_headline, old_headline = (headline or "").strip(), (existing.headline if existing else "").strip()
    # A second headline the same day joins the first: each completed initiative keeps its sentence.
    final_headline = (f"{old_headline} {new_headline}" if old_headline and new_headline and new_headline not in old_headline
                      else old_headline if new_headline and new_headline in old_headline else new_headline or old_headline)
    if final in ("minor", "major") and not in_progress and base is not None and not final_headline:
        why = f"completes the {', '.join(n for n, _ in completes)} initiative" if completes else f"was asked to be {final}"
        raise ReleaseError(f"this release is {final} ({why}): say what changed for users with a headline (--headline \"...\")")

    groups: list[tuple[str, list[str]]] = [(g.label, list(g.items)) for g in (existing.groups if existing else [])]
    if item is not None:
        label, bullet = item
        for name, items in groups:
            if name == label:
                if bullet not in items:
                    items.append(bullet)
                break
        else:
            groups.append((label, [bullet]))
    recorded = list(existing.completes) if existing else []
    recorded += [n for n, _ in completes if n not in recorded]
    entry_text = _render(version, today, final_headline, recorded, groups, list(existing.bug_fixes) if existing else [], in_progress)
    return ReleaseResult(_place(about_text, entry_text, replace_newest=existing is not None), version, final,
                         [n for n, _ in completes], created=existing is None)


def decline_in_texts(product_after: str, about_text: str, wbs: str, **kw) -> ReleaseResult | None:
    """The release recording the initiatives that declining `wbs` completes (its last open member is gone), else None."""
    after = product_parser._parse_text(product_after)
    if not completed_by(about_parser._parse_text(about_text), after, wbs):
        return None
    return record_release(about_text, after, wbs, **kw)


def release_in_texts(product_before: str, product_after: str, about_text: str, wbs: str, **kw) -> ReleaseResult | None:
    """None when `wbs` was already Released before the change, or is internal and completes no initiative (nothing to record for
    users), else the release for the PRODUCT.MD texts."""
    before = _features(product_parser._parse_text(product_before)).get(wbs)
    if before is not None and before[0].status == FeatureStatus.released:
        return None
    after = product_parser._parse_text(product_after)
    now = _features(after).get(wbs)
    if now is not None and now[0].internal and not completed_by(about_parser._parse_text(about_text), after, wbs):
        return None     # internal work has nothing for users; it is recorded only when it completes an initiative
    return record_release(about_text, after, wbs, **kw)
