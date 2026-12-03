from __future__ import annotations
import re
from pathlib import Path

from ..fileio import _atomic_write, _lock_for
from ..manifest import normalize_name
from ..models import (
    AboutDoc, ChangelogEntry, ChangelogGroup,
    RoadmapSection, RoadmapUpdate, Initiative, InitiativeUpdate,
)


def parse(path: Path) -> AboutDoc:
    # ABOUT.MD is optional (a project may have only PRODUCT.MD and BUGS.MD): no file reads as an empty changelog and roadmap.
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return _parse_text(text)


def _parse_text(text: str) -> AboutDoc:
    changelog: list[ChangelogEntry] = []
    roadmap: list[RoadmapSection] = []

    # Split on top-level # headings
    top_sections: dict[str, str] = {}
    for m in re.finditer(r"\n# ([^\n]+)\n(.*?)(?=\n# |\Z)", "\n" + text, re.DOTALL):
        top_sections[m.group(1).strip()] = m.group(2)

    # Parse changelog entries
    changelog_text = top_sections.get("Changelog", "")
    for em in re.finditer(r"\n## ([^\n]+)\n(.*?)(?=\n## |\Z)", "\n" + changelog_text, re.DOTALL):
        version_header = em.group(1).strip()
        in_progress = "(in progress)" in version_header.lower()
        version = re.sub(r"\s*\(.*?\)", "", version_header).strip()
        dm = re.search(r"\((\d{4}-\d{2}-\d{2})\)", version_header)
        entry_date = dm.group(1) if dm else ""
        entry_body = em.group(2)
        completes: list[str] = []
        for cm in re.finditer(r"<!--\s*completes:\s*(.*?)\s*-->", entry_body, re.DOTALL):
            completes += [n.strip() for n in cm.group(1).split(";") if n.strip()]
        entry_body = re.sub(r"<!--.*?-->", "", entry_body, flags=re.DOTALL)
        headline_lines: list[str] = []

        groups: list[ChangelogGroup] = []
        bug_fixes: list[str] = []
        current_label: str | None = None
        current_items: list[str] = []

        for line in entry_body.splitlines():
            bold_m = re.match(r"^\*\*(.+?)\*\*\s*$", line.strip())
            bullet_m = re.match(r"^[-*]\s+(.+)", line.strip())

            if bold_m:
                # Save previous group
                if current_label is not None:
                    if current_label.lower() == "bug fixes":
                        bug_fixes.extend(current_items)
                    else:
                        groups.append(ChangelogGroup(label=current_label, items=current_items))
                current_label = bold_m.group(1).strip()
                current_items = []
            elif bullet_m and current_label is not None:
                current_items.append(bullet_m.group(1).strip())
            elif current_label is None and line.strip():
                headline_lines.append(line.strip())

        # Flush last group
        if current_label is not None:
            if current_label.lower() == "bug fixes":
                bug_fixes.extend(current_items)
            else:
                groups.append(ChangelogGroup(label=current_label, items=current_items))

        changelog.append(ChangelogEntry(
            version=version,
            in_progress=in_progress,
            date=entry_date,
            headline=" ".join(headline_lines),
            completes=completes,
            groups=groups,
            bug_fixes=bug_fixes,
        ))

    # Parse roadmap sections
    roadmap_text = top_sections.get("Roadmap")
    # A file with no `# Roadmap` heading (Account Insights' ABOUT.MD keeps `## Initiatives` and `## Backlog` straight under its
    # title) still has them: read those two sections wherever they sit, outside the changelog.
    bare = roadmap_text is None
    if bare:
        roadmap_text = "\n".join(body for name, body in top_sections.items() if name != "Changelog") if top_sections else text
    initiatives: list[Initiative] = []
    # Skip any preamble before first ## heading
    for sm in re.finditer(r"\n## ([^\n]+)\n(.*?)(?=\n## |\Z)", "\n" + roadmap_text, re.DOTALL):
        name = sm.group(1).strip()
        body = sm.group(2)
        if bare and name not in ("Initiatives", "Backlog"):
            continue
        if name == "Initiatives":
            initiatives = _parse_initiatives(body)
        else:
            items = [
                m.group(1).strip()
                for m in re.finditer(r"^[-*]\s+(.+)", body, re.MULTILINE)
            ]
            # For "1.0.0" section the body is prose, not bullets
            if not items:
                plain = body.strip()
                if plain:
                    items = [plain]
            roadmap.append(RoadmapSection(name=name, items=items))

    return AboutDoc(raw_text=text, changelog=changelog, roadmap=roadmap, initiatives=initiatives)


def update_roadmap(path: Path, update: RoadmapUpdate) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_update_roadmap(text, update))


# ── Pure transform functions (text-in / text-out, no I/O) ────────────────────

_INITIATIVE_HEADING_RE = re.compile(r"^(.*?)\s*\((Major|Minor)\)\s*$")


def _parse_initiatives(body: str) -> list[Initiative]:
    """Parse the Initiatives section body: one ### heading per initiative,
    tagged (Major) or (Minor), with WBS feature codes as bullet items."""
    parts = re.split(r"^### ([^\n]+)\n", body, flags=re.MULTILINE)
    # parts[0] is any preamble before the first heading - ignored, every
    # initiative must be named.
    initiatives: list[Initiative] = []
    for i in range(1, len(parts) - 1, 2):
        heading = parts[i].strip()
        m = _INITIATIVE_HEADING_RE.match(heading)
        name = m.group(1).strip() if m else heading
        kind = m.group(2).lower() if m else "minor"
        ini_body = parts[i + 1]
        items = [mm.group(1).strip() for mm in re.finditer(r"^[-*]\s+(.+)", ini_body, re.MULTILINE)]
        initiatives.append(Initiative(name=name, kind=kind, items=items))
    return initiatives


def _format_initiatives(initiatives: list[Initiative] | list[InitiativeUpdate]) -> str:
    lines: list[str] = []
    for ini in initiatives:
        label = "Major" if ini.kind == "major" else "Minor"
        items = ini.items if hasattr(ini, "items") else ini.wbs
        lines.append(f"### {ini.name} ({label})")
        lines.extend(f"- {item}" for item in items)
        lines.append("")
    return "\n".join(lines)


def _replace_roadmap_section(src: str, section_name: str, new_items: list[str]) -> str:
    body = "\n".join(f"- {item}" for item in new_items) if new_items else ""
    pattern = rf"(## {re.escape(section_name)}\n)(.*?)(?=\n## |\n# |\Z)"
    replacement = rf"\g<1>{body}\n"
    result, n = re.subn(pattern, replacement, src, flags=re.DOTALL)
    if n == 0:
        return src
    return result


def transform_update_roadmap(text: str, update: RoadmapUpdate) -> str:
    return _replace_roadmap_section(text, "Backlog", update.backlog)


def transform_update_initiatives(text: str, initiatives: list[InitiativeUpdate]) -> str:
    content = _format_initiatives(initiatives)
    pattern = rf"(## {re.escape('Initiatives')}\n)(.*?)(?=\n## |\n# |\Z)"
    result, n = re.subn(pattern, rf"\g<1>{content}", text, flags=re.DOTALL)
    if n == 0:
        # No existing "## Initiatives" heading - insert one before "## Backlog",
        # or at the end of the Roadmap section if there's no Backlog either.
        insertion = f"## Initiatives\n\n{content}"
        pattern = r"(\n## Backlog\n)"
        result, n = re.subn(pattern, f"\n{insertion}\\1", text, count=1)
        if n == 0:
            result = text.rstrip("\n") + f"\n\n{insertion}".rstrip("\n") + "\n"
    return result




def _unreadable_initiatives(text: str) -> bool:
    """True when the file has `### ` initiative headings under `## Initiatives` that the parser did not read back, so rewriting the
    section from the parsed list would delete them."""
    m = re.search(r"(?:^|\n)## Initiatives\n(.*?)(?=\n## |\n# |\Z)", text, flags=re.DOTALL)
    if not m:
        return False
    return len(re.findall(r"^### ", m.group(1), flags=re.MULTILINE)) != len(_parse_text(text).initiatives)


def transform_add_to_initiative(text: str, name: str, kind: str, codes: list[str]) -> str:
    """List `codes` under the initiative called `name` (matched ignoring case and spacing), creating it with
    `kind` when the roadmap has none. Other initiatives and their members are kept."""
    if _unreadable_initiatives(text):
        raise ValueError("ABOUT.MD has initiatives that could not be read; refusing to rewrite the section")
    updates = [InitiativeUpdate(name=i.name, kind=i.kind, wbs=list(i.items)) for i in _parse_text(text).initiatives]
    hit = next((u for u in updates if normalize_name(u.name) == normalize_name(name)), None)
    if hit is None:
        hit = InitiativeUpdate(name=name, kind="major" if kind == "major" else "minor", wbs=[])
        updates.append(hit)
    hit.wbs.extend(c for c in codes if c not in hit.wbs)
    return transform_update_initiatives(text, updates)


def transform_remove_from_initiative(text: str, name: str, code: str) -> str:
    """Take `code` out of the initiative called `name`. The initiative stays, even if it ends up empty."""
    if _unreadable_initiatives(text):
        raise ValueError("ABOUT.MD has initiatives that could not be read; refusing to rewrite the section")
    updates = [InitiativeUpdate(name=i.name, kind=i.kind, wbs=list(i.items)) for i in _parse_text(text).initiatives]
    hit = next((u for u in updates if normalize_name(u.name) == normalize_name(name)), None)
    if hit is None:
        raise ValueError(f"No initiative called {name!r}")
    if code not in hit.wbs:
        raise ValueError(f"{code} is not in initiative {hit.name!r}")
    hit.wbs.remove(code)
    return transform_update_initiatives(text, updates)


def transform_rewrite_wbs_refs(text: str, old: str, new: str) -> str:
    """Point initiative members at a feature's new WBS code after a move.

    Only unprefixed bullet items inside `## Initiatives` are touched: a `project:WBS`
    item points at a different project's feature, so it is not this file's to
    rewrite. Free-text mentions elsewhere are left alone."""
    m = re.search(r"(## Initiatives\n)(.*?)(?=\n## |\n# |\Z)", text, flags=re.DOTALL)
    if not m:
        return text
    item = re.compile(rf"^([-*]\s+){re.escape(old)}(\s*)$", re.MULTILINE)
    body = item.sub(lambda mm: f"{mm.group(1)}{new}{mm.group(2)}", m.group(2))
    return text[:m.start(2)] + body + text[m.end(2):]
