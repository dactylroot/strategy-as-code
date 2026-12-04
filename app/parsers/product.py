from __future__ import annotations
import re
from datetime import date
from pathlib import Path

from ..fileio import _atomic_write, _lock_for
from ..models import (
    Feature, FeatureStatus, WBSArea, WBSSubArea,
    ScopeItem, ScopeGroup, UserPersona, ProductDoc, NewFeature, FeatureUpdate,
)

# Scoped/Scored are matched here for backward compatibility with rows written
# before those became derived (never stored) states - see _normalize_status_str.
_STATUS_PAT = r"(?:Released|Live|Planned|Gap|Idea|Scoped|Scored|In-Progress|Declined)"

_LEGACY_STATUS_ALIASES = {"Scoped": "Idea", "Scored": "Idea"}


def _normalize_status_str(status_str: str) -> str:
    """Map legacy literal Scoped/Scored text to Idea; Scoped/Scored are now
    derived from WBS/Notes/Value/Effort rather than stored explicitly."""
    return _LEGACY_STATUS_ALIASES.get(status_str, status_str)


# Cap on how many physical lines a single row can be recovered from - guards
# against a row whose closing "|" was itself lost (or never existed) eating
# every following row for the rest of the block.
_MAX_ROW_RECOVERY_LINES = 50


# A line that opens a new feature row ("| 1.2.3 |", "| 2.1.2a |") or a new heading. A buffered row whose
# closing "|" is missing ends here instead of swallowing the line: continuation lines of a split cell are
# note text, which never starts like either.
_NEW_BLOCK_LINE = re.compile(r"^(?:\|\s*\d+\.\d+\.\d+[a-z]?\s*\||#{1,6}\s)")


def _heal_unterminated(buf: list[str]) -> tuple[str, int]:
    """Close a buffered row that never got its closing "|": the row text with " |" appended, and how many
    trailing blank lines it had absorbed (they belong after the row, not in its last cell)."""
    blanks = 0
    while buf and buf[-1] == "":
        buf.pop()
        blanks += 1
    return "<br>".join(buf) + " |", blanks


_DATE_CELL = re.compile(r"\d{4}-\d{2}-\d{2}")
# The Audience column (12th): blank or `user` is user-facing, `internal` is technical work users never see.
_AUDIENCE_WORDS = ("", "user", "internal")
AUDIENCE_COL = 11


def _is_internal(cells: list[str]) -> bool:
    return len(cells) > AUDIENCE_COL and cells[AUDIENCE_COL].strip().lower() == "internal"


_NAME_CELL = re.compile(r"[A-Z][\w'.-]*(?: [A-Z][\w'.-]*){0,3}")


def _tail_ok(cells: list[str]) -> bool:
    """Whether the cells after Notes read as Flag | Owner | UAT Confirmed | Created | Last Updated: a flag word, an email or a
    name, Yes/No, and dates. Text from a note fails this, which is how a note that contains a raw "|" is told from a column."""
    flag = cells[6].lower() if len(cells) > 6 else ""
    owner = cells[7] if len(cells) > 7 else ""
    uat = cells[8].lower() if len(cells) > 8 else ""
    audience = cells[11].lower() if len(cells) > 11 else ""
    return (len(cells) <= 12
            and audience in _AUDIENCE_WORDS
            and flag in ("", "gap", "flagged", "true", "false", "yes", "no")
            and (not owner or ("@" in owner and " " not in owner)
                 or (" " not in owner and len(owner) <= 30 and not _DATE_CELL.fullmatch(owner) and not owner[0].isdigit())
                 or bool(_NAME_CELL.fullmatch(owner.replace("&#124;", "").replace("  ", " ").strip())))
            and uat in ("", "yes", "no", "true", "false")
            and all(not c or _DATE_CELL.fullmatch(c) for c in cells[9:11]))


def _fold_notes(cells: list[str]) -> list[str]:
    """A raw "|" inside a note splits it into extra cells and shifts Owner and the columns after it, so a fragment of the note
    read as the owner. When the trailing columns do not read as columns, join the fewest cells after Notes back into the note
    (with " | ") until they do. A row that reads fine, or that cannot be made to, is left as it is."""
    if len(cells) <= 6 or _tail_ok(cells):
        return cells
    for extra in range(1, len(cells) - 5):
        merged = cells[:5] + [" | ".join(cells[5:6 + extra])] + cells[6 + extra:]
        if _tail_ok(merged):
            return merged
    return cells


def _parse_feature_rows(block: str) -> list[list[str]]:
    """Split a feature table block into rows. Normally one row is one
    physical line, but a note saved before newlines were escaped (see
    transform_feature_notes) can still have literal line breaks sitting in
    an old file, splitting its row across several lines. Recover those by
    buffering lines - starting at one that opens with "|" but doesn't close
    with it - until a line closes the row, rejoining the buffered lines with
    "<br>" so the recovered cell reads the same as a properly-escaped one.
    This makes already-corrupted rows reappear instead of being silently
    dropped. A buffered row ends early, without being joined to anything, at
    a line that opens the next row or a heading (its own closing "|" was
    simply lost)."""
    rows = []
    buf: list[str] | None = None

    def add(row_text: str) -> None:
        rows.append(_fold_notes([c.strip() for c in row_text.split("|")[1:-1]]))

    for raw_line in block.splitlines():
        line = raw_line.strip()
        if buf is not None:
            if _NEW_BLOCK_LINE.match(line):
                add(_heal_unterminated(buf)[0])
                buf = None
            else:
                buf.append(line)
                if line.endswith("|") or len(buf) >= _MAX_ROW_RECOVERY_LINES:
                    add("<br>".join(buf))
                    buf = None
                continue
        if not line.startswith("|"):
            continue
        if line.endswith("|"):
            add(line)
        else:
            buf = [line]
    if buf is not None:
        add(_heal_unterminated(buf)[0])
    return rows


def _normalize_corrupted_rows(text: str) -> str:
    """Rejoin any table row split across multiple physical lines by an
    unescaped line break saved before notes were escaped (see
    transform_feature_notes), so the single-line regexes below (status/name/
    notes/score updates) can find and replace it. Applied at the start of
    every write so touching the file for any reason self-heals rows
    corrupted by older versions of this code. A row that is only missing its
    closing "|" is closed, not joined to the row or heading after it."""
    out_lines = []
    buf: list[str] | None = None
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if buf is not None:
            if _NEW_BLOCK_LINE.match(line):
                row, blanks = _heal_unterminated(buf)
                out_lines.append(row)
                out_lines.extend([""] * blanks)
                buf = None
            else:
                buf.append(line)
                if line.endswith("|") or len(buf) >= _MAX_ROW_RECOVERY_LINES:
                    out_lines.append("<br>".join(buf))
                    buf = None
                continue
        if not line.startswith("|") or line.endswith("|"):
            out_lines.append(raw_line)
        else:
            buf = [line]
    if buf is not None:
        out_lines.extend(buf)
    return "\n".join(out_lines)


def parse(path: Path) -> ProductDoc:
    text = path.read_text(encoding="utf-8")
    return _parse_text(text)


def _parse_text(text: str) -> ProductDoc:
    # Title - strip common suffixes like " - Product Overview", " - Overview", etc.
    title_m = re.match(r"^# (.+)", text)
    raw_title = title_m.group(1).strip() if title_m else ""
    title = re.sub(r"\s*[-–]\s*(Product\s+)?Overview\s*$", "", raw_title, flags=re.IGNORECASE).strip()

    # Split into ## sections; capture heading and content
    sections: dict[str, str] = {}
    for m in re.finditer(r"\n## ([^\n]+)\n(.*?)(?=\n## |\Z)", text, re.DOTALL):
        heading = m.group(1).strip()
        content = m.group(2).rstrip()
        # Strip trailing horizontal rule
        content = re.sub(r"\n---\s*$", "", content).strip()
        sections[heading] = content

    summary       = sections.get("Summary",        "")
    users_md      = sections.get("Users",           "")
    scope_md      = sections.get("Product Scope",   "")
    workflows_md  = sections.get("Core Workflows",  "")

    # Users: ### Name\nDescription
    users: list[UserPersona] = []
    for m in re.finditer(r"### ([^\n]+)\n(.*?)(?=\n### |\Z)", sections.get("Users", ""), re.DOTALL):
        users.append(UserPersona(name=m.group(1).strip(), description=m.group(2).strip()))

    # Product scope: ### Group\n- items
    scope_groups: list[ScopeGroup] = []
    for gm in re.finditer(r"### ([^\n]+)\n(.*?)(?=\n### |\Z)", sections.get("Product Scope", ""), re.DOTALL):
        items: list[ScopeItem] = []
        for line in gm.group(2).splitlines():
            stripped = line.strip()
            if not stripped.startswith("-"):
                continue
            stripped = stripped[1:].strip()
            # Handle sub-items (leading spaces in original)
            if stripped.startswith("-"):
                stripped = stripped[1:].strip()
            complete = "~~" in stripped or "🎆" in stripped
            text_clean = re.sub(r"~~(.+?)~~", r"\1", stripped).replace("🎆", "").strip()
            tag = re.search(r"\s*\(WBS (\d+\.\d+)\)\s*$", text_clean)
            if tag:
                text_clean = text_clean[:tag.start()].rstrip()
            items.append(ScopeItem(text=text_clean, complete=complete, wbs=tag.group(1) if tag else None))
        scope_groups.append(ScopeGroup(title=gm.group(1).strip(), items=items))

    workflows_md = sections.get("Core Workflows", "")

    # Features: ### N. Area > #### N.N SubArea > | table |
    wbs_areas: list[WBSArea] = []
    features_text = sections.get("Features", "")
    l1_pat = re.compile(r"^### (\d+)\. (.+)$", re.MULTILINE)
    l1_list = list(l1_pat.finditer(features_text))

    for i, l1 in enumerate(l1_list):
        area_num = int(l1.group(1))
        area_title = l1.group(2).strip()
        start = l1.end()
        end = l1_list[i + 1].start() if i + 1 < len(l1_list) else len(features_text)
        area_block = features_text[start:end]

        sub_areas: list[WBSSubArea] = []
        l2_pat = re.compile(r"^#### (\d+\.\d+) (.+)$", re.MULTILINE)
        l2_list = list(l2_pat.finditer(area_block))

        for j, l2 in enumerate(l2_list):
            sub_prefix = l2.group(1).strip()
            sub_title = l2.group(2).strip()
            sub_start = l2.end()
            sub_end = l2_list[j + 1].start() if j + 1 < len(l2_list) else len(area_block)
            sub_block = area_block[sub_start:sub_end]

            features: list[Feature] = []
            for cells in _parse_feature_rows(sub_block):
                if len(cells) < 3:
                    continue
                wbs_code, feat_name, status_str = cells[0], cells[1], cells[2]
                # Skip header and separator rows
                if not wbs_code or wbs_code.lower() == "wbs" or set(wbs_code) <= {"-", " "}:
                    continue
                try:
                    status = FeatureStatus(_normalize_status_str(status_str))
                except ValueError:
                    continue
                # 6-column format: WBS | Name | Status | Value | Effort | Notes
                # 7-column format: adds Flag
                # 8/9-column format: adds Owner / UAT Confirmed
                # 10/11-column format: adds Created At / Last Updated
                # 4-column format: WBS | Name | Status | Notes (legacy)
                if len(cells) >= 6:
                    value   = int(cells[3]) if cells[3].isdigit() else None
                    effort  = int(cells[4]) if cells[4].isdigit() else None
                    notes   = cells[5] if len(cells) > 5 else ""
                    flagged = len(cells) >= 7 and cells[6].strip().lower() in ("gap", "flagged", "true")
                    owner   = cells[7].strip() if len(cells) > 7 and cells[7].strip() else None
                    uat_confirmed = len(cells) > 8 and cells[8].strip().lower() in ("yes", "true")
                else:
                    value, effort = None, None
                    notes   = cells[3] if len(cells) > 3 else ""
                    flagged = False
                    owner = None
                    uat_confirmed = False
                created_at = cells[9].strip() if len(cells) > 9 and cells[9].strip() else None
                last_updated = cells[10].strip() if len(cells) > 10 and cells[10].strip() else None
                features.append(Feature(wbs=wbs_code, name=feat_name, status=status,
                                        value=value, effort=effort, notes=notes,
                                        flagged=flagged, owner=owner, uat_confirmed=uat_confirmed,
                                        internal=_is_internal(cells),
                                        created_at=created_at, last_updated=last_updated))

            sub_areas.append(WBSSubArea(wbs_prefix=sub_prefix, title=sub_title, features=features))

        wbs_areas.append(WBSArea(number=area_num, title=area_title, sub_areas=sub_areas))

    gaps_md = sections.get("Known Gaps for Team Discussion", "")

    return ProductDoc(
        raw_text=text,
        title=title,
        summary=summary,
        users=users,
        users_md=users_md,
        scope_groups=scope_groups,
        scope_md=scope_md,
        workflows_md=workflows_md,
        wbs_areas=wbs_areas,
        gaps_md=gaps_md,
    )


def update_feature_status(path: Path, wbs: str, new_status: FeatureStatus) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_feature_status(text, wbs, new_status))


def update_feature_name(path: Path, wbs: str, new_name: str) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_feature_name(text, wbs, new_name))


def update_feature_notes(path: Path, wbs: str, new_notes: str) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_feature_notes(text, wbs, new_notes))


def _replace_section(text: str, heading: str, new_content: str) -> str:
    """Replace the content of a ## section while preserving all other sections.

    Keeps the file's usual convention of one blank line between a heading and
    its body and one blank line before the next heading - group(1) is just
    the heading line itself, and the lookahead leaves the next section's
    leading "\n" untouched, so the replacement supplies exactly one blank
    line on each side (none at all if the new body is empty).
    """
    pattern = rf"(## {re.escape(heading)}\n)(.*?)(?=\n## |\Z)"
    body = new_content.strip()
    replacement = f"\n{body}\n" if body else ""
    result, n = re.subn(pattern, lambda m: m.group(1) + replacement, text, flags=re.DOTALL)
    if n == 0:
        raise ValueError(f"Section '## {heading}' not found")
    return result


def update_users(path: Path, new_markdown: str) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_users(text, new_markdown))


def update_workflows(path: Path, new_markdown: str) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_workflows(text, new_markdown))


def update_scope(path: Path, new_markdown: str) -> None:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        _atomic_write(path, transform_scope(text, new_markdown))


def move_feature(path: Path, wbs: str, target_prefix: str) -> Feature:
    """Move a feature row from its current sub-area to target_prefix, assigning a new WBS code."""
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        new_text, feature = transform_move_feature(text, wbs, target_prefix)
        _atomic_write(path, new_text)
        return feature


def add_feature(path: Path, req: NewFeature) -> Feature:
    lock = _lock_for(path)
    with lock:
        text = path.read_text(encoding="utf-8")
        new_text, feature = transform_add_feature(text, req)
        _atomic_write(path, new_text)
        return feature


# ── Pure transform functions (text-in / text-out, no I/O) ────────────────────

def _cell_text(value: str) -> str:
    """Make free text safe for one table cell. A line break would split the row across physical lines and a
    literal "|" would add a column (shifting every later cell, and with a duplicated tail on the next write);
    "&#124;" survives the plain split("|") the row regexes use and renders as "|" in HTML, the same encoding
    bugs.py uses. Idempotent: "&" is left alone, so re-saving already-escaped text changes nothing."""
    return (str(value).replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")
            .replace("|", "&#124;"))


def _touch_last_updated(text: str, wbs: str) -> str:
    """Bump the Last Updated (11th) column to today - called at the end of
    every mutating feature transform, mirroring the Created At column that's
    stamped once at add time."""
    return _set_feature_trailing_cell(text, wbs, 10, date.today().isoformat())


def transform_feature_status(text: str, wbs: str, new_status: FeatureStatus) -> str:
    text = _normalize_corrupted_rows(text)
    pattern = rf"^(\| {re.escape(wbs)} \| [^|]+ \|)[ ]+{_STATUS_PAT}[ ]+(\| .*)$"
    new_text, n = re.subn(pattern, rf"\1 {new_status.value} \2", text, flags=re.MULTILINE)
    if n != 1:
        raise ValueError(f"Expected 1 match for WBS {wbs!r}, got {n}")
    return _touch_last_updated(new_text, wbs)


def transform_feature_name(text: str, wbs: str, new_name: str) -> str:
    text = _normalize_corrupted_rows(text)
    pattern = re.compile(
        rf"^(\| {re.escape(wbs)} \| )[^|]+(\| {_STATUS_PAT} \| .*\|)$",
        re.MULTILINE,
    )
    new_name = _cell_text(new_name)
    new_text, n = pattern.subn(lambda m: f"{m.group(1)}{new_name} {m.group(2)}", text)
    if n != 1:
        raise ValueError(f"Expected 1 match for WBS {wbs!r}, got {n}")
    return _touch_last_updated(new_text, wbs)


def transform_feature_notes(text: str, wbs: str, new_notes: str) -> str:
    text = _normalize_corrupted_rows(text)
    new_notes = _cell_text(new_notes)
    # Match 6-column rows; any trailing columns (Flag/Owner/UAT Confirmed)
    # captured in group 3 and preserved as-is, however many there are.
    pattern = re.compile(
        rf"^(\| {re.escape(wbs)} \| [^|]+ \| {_STATUS_PAT} \|[^|]*\|[^|]*\|)([^|]*)(\|.*)$",
        re.MULTILINE,
    )
    new_text, n = pattern.subn(lambda m: f"{m.group(1)} {new_notes} {m.group(3)}", text)
    if n == 1:
        return _touch_last_updated(new_text, wbs)
    # Fallback: legacy 4-col or missing notes column
    pattern4 = re.compile(
        rf"^(\| {re.escape(wbs)} \| [^|]+ \| {_STATUS_PAT} \|)(?:[^|]*\|)?$",
        re.MULTILINE,
    )
    new_text, n = pattern4.subn(lambda m: f"{m.group(1)}  |  | {new_notes} |", text)
    if n != 1:
        raise ValueError(f"Expected 1 match for WBS {wbs!r}, got {n}")
    return _touch_last_updated(new_text, wbs)


def _normalize_feature_cells(cells: list[str]) -> list[str]:
    """Normalise a parsed feature row to at least 6 columns
    (WBS|Name|Status|Value|Effort|Notes), preserving any trailing
    Flag/Owner/UAT-Confirmed columns as-is."""
    if len(cells) == 4:
        return [cells[0], cells[1], cells[2], "", "", cells[3]]
    if len(cells) == 5:
        return [cells[0], cells[1], cells[2], cells[3], "", cells[4]]
    return list(cells)


def _set_feature_trailing_cell(text: str, wbs: str, index: int, value: str) -> str:
    """Set the trailing column at `index` (0-based; 6=Flag, 7=Owner, 8=UAT
    Confirmed, 9=Created At, 10=Last Updated) on a feature row, padding with
    empty columns as needed and preserving every other trailing column
    untouched. Drops the trailing columns entirely if none of them end up
    populated."""
    text = _normalize_corrupted_rows(text)
    pattern = re.compile(
        rf"^\| {re.escape(wbs)} \| [^|]+ \| {_STATUS_PAT} \|.*\|$",
        re.MULTILINE,
    )

    def _replace(m: re.Match) -> str:
        cells = _normalize_feature_cells([c.strip() for c in m.group(0).split("|")[1:-1]])
        while len(cells) <= index:
            cells.append("")
        cells[index] = value
        while len(cells) > AUDIENCE_COL and not cells[-1]:
            cells.pop()             # a blank Audience is the default; leave no empty cell for it
        if not any(cells[6:]):
            cells = cells[:6]
        return "| " + " | ".join(cells) + " |"

    new_text, n = pattern.subn(_replace, text)
    if n != 1:
        raise ValueError(f"Expected 1 match for WBS {wbs!r}, got {n}")
    return new_text


def transform_feature_flagged(text: str, wbs: str, flagged: bool) -> str:
    """Set or clear the gap flag (7th column) on a feature row."""
    text = _set_feature_trailing_cell(text, wbs, 6, "gap" if flagged else "")
    return _touch_last_updated(text, wbs)


def transform_feature_owner(text: str, wbs: str, owner: str | None) -> str:
    """Set or clear the Owner (8th column) on a feature row."""
    text = _set_feature_trailing_cell(text, wbs, 7, _cell_text(owner or ""))
    return _touch_last_updated(text, wbs)


def _ensure_audience_header(text: str, wbs: str) -> str:
    """Widen the header of the table holding `wbs` to name the Audience column, so the 12th cell renders as a
    column on a forge and not as a stray cell. Columns the header lacks before it are named too."""
    lines = text.split("\n")
    row = next((i for i, l in enumerate(lines) if l.startswith(f"| {wbs} |")), None)
    if row is None:
        return text
    head = row
    while head > 0 and not lines[head].lstrip().lower().startswith("| wbs |"):
        head -= 1
        if not lines[head].startswith("|"):
            return text
    if head + 1 >= len(lines):
        return text
    names = [c.strip() for c in lines[head].strip().split("|")[1:-1]]
    if len(names) > AUDIENCE_COL:
        return text
    full = [c.strip() for c in _SUB_TABLE_HEADER.split("\n")[0].split("|")[1:-1]]
    names += full[len(names):AUDIENCE_COL + 1]
    lines[head] = "| " + " | ".join(names) + " |"
    lines[head + 1] = "| " + " | ".join("-" * max(3, len(n)) for n in names) + " |"
    return "\n".join(lines)


def transform_feature_audience(text: str, wbs: str, internal: bool) -> str:
    """Mark a feature internal (technical work users never see) or user-facing (the default: the column is blank)."""
    text = _set_feature_trailing_cell(text, wbs, AUDIENCE_COL, "internal" if internal else "")
    if internal:
        text = _ensure_audience_header(text, wbs)
    return _touch_last_updated(text, wbs)


def transform_feature_uat(text: str, wbs: str, uat_confirmed: bool) -> str:
    """Set or clear the UAT Confirmed (9th column) on a feature row."""
    text = _set_feature_trailing_cell(text, wbs, 8, "Yes" if uat_confirmed else "")
    return _touch_last_updated(text, wbs)


def get_feature_status(text: str, wbs: str) -> FeatureStatus | None:
    """Return the current status of a feature without a full parse."""
    m = re.search(
        rf"^\| {re.escape(wbs)} \| [^|]+ \| ({_STATUS_PAT}) \|",
        text, re.MULTILINE,
    )
    if not m:
        return None
    try:
        return FeatureStatus(_normalize_status_str(m.group(1).strip()))
    except ValueError:
        return None


def transform_feature_score(text: str, wbs: str, value: int | None, effort: int | None) -> str:
    """Update value and effort columns; pass None to clear a column.

    Normalises legacy 4-col rows to 6-col."""
    text = _normalize_corrupted_rows(text)
    v_str = f" {value} " if value is not None else "  "
    e_str = f" {effort} " if effort is not None else " "
    # 6-column row; any trailing columns (Flag/Owner/UAT Confirmed) preserved
    # as-is in group 2, however many there are.
    pat6 = re.compile(
        rf"^(\| {re.escape(wbs)} \| [^|]+ \| {_STATUS_PAT} \|)[^|]*\|[^|]*(\|[^|]*\|.*)$",
        re.MULTILINE,
    )
    new_text, n = pat6.subn(lambda m: f"{m.group(1)}{v_str}|{e_str}{m.group(2)}", text)
    if n == 1:
        return _touch_last_updated(new_text, wbs)
    # Legacy 4-column row: expand to 6 columns by inserting value/effort before notes
    pat4 = re.compile(
        rf"^(\| {re.escape(wbs)} \| [^|]+ \| {_STATUS_PAT} \|)([^|]*)(\|)$",
        re.MULTILINE,
    )
    new_text, n = pat4.subn(lambda m: f"{m.group(1)}{v_str}|{e_str}|{m.group(2)}{m.group(3)}", text)
    if n != 1:
        raise ValueError(f"Expected 1 match for WBS {wbs!r}, got {n}")
    return _touch_last_updated(new_text, wbs)


def transform_users(text: str, new_markdown: str) -> str:
    return _replace_section(text, "Users", new_markdown)


def transform_workflows(text: str, new_markdown: str) -> str:
    return _replace_section(text, "Core Workflows", new_markdown)


def transform_scope(text: str, new_markdown: str) -> str:
    return _replace_section(text, "Product Scope", new_markdown)


def transform_add_feature(text: str, req: NewFeature, *, created_at: str | None = None) -> tuple[str, Feature]:
    text = _normalize_corrupted_rows(text)
    sub_pattern = re.compile(rf"^#### {re.escape(req.wbs_prefix)} .+$", re.MULTILINE)
    sub_m = sub_pattern.search(text)
    if not sub_m:
        raise ValueError(f"Sub-area {req.wbs_prefix!r} not found")

    existing = re.findall(rf"^\| {re.escape(req.wbs_prefix)}\.(\d+) \|", text, re.MULTILINE)
    next_num = max((int(n) for n in existing), default=0) + 1
    new_wbs = f"{req.wbs_prefix}.{next_num}"

    after_header = text[sub_m.end():]
    next_header = re.search(r"\n(?:#{3,4}) ", after_header)
    sub_block = after_header[:next_header.start()] if next_header else after_header

    last_row_m = None
    for m in re.finditer(r"^\|.+\|$", sub_block, re.MULTILINE):
        last_row_m = m

    if last_row_m is None:
        raise ValueError(f"No table found in sub-area {req.wbs_prefix!r}")

    v_str = str(req.value) if req.value is not None else ""
    e_str = str(req.effort) if req.effort is not None else ""
    encoded_notes = _cell_text(req.notes)
    encoded_name = _cell_text(req.name)
    # created_at is only ever passed by transform_move_feature, to carry a
    # feature's original creation date across a WBS reassignment rather than
    # resetting it - a brand-new feature always gets today's date.
    created_at_col = created_at or date.today().isoformat()
    last_updated_col = date.today().isoformat()
    new_row = (f"| {new_wbs} | {encoded_name} | {req.status.value} | {v_str} | {e_str} | {encoded_notes} | "
               f" | {req.owner or ''} |  | {created_at_col} | {last_updated_col} |" + (" internal |" if req.internal else ""))
    insert_pos = sub_m.end() + last_row_m.end()
    new_text = text[:insert_pos] + "\n" + new_row + text[insert_pos:]
    if req.internal:
        new_text = _ensure_audience_header(new_text, new_wbs)
    return new_text, Feature(
        wbs=new_wbs, name=encoded_name, status=req.status, notes=encoded_notes,
        value=req.value, effort=req.effort, owner=req.owner, internal=req.internal,
        created_at=created_at_col, last_updated=last_updated_col,
    )


def transform_decline_feature(text: str, wbs: str, reason: str, today: str) -> str:
    """Retire a feature: status Declined, Value and Effort cleared, and "Declined (date): reason." leads its notes.
    The row stays, so its code, its initiative and bug references and its reason are kept."""
    reason = reason.strip().rstrip(".").strip()
    if not reason:
        raise ValueError("A reason is required to decline a feature")
    if "|" in reason:
        raise ValueError("Reason cannot contain '|'")
    feature = next((f for f in _parse_text(text).all_features if f.wbs == wbs), None)
    if feature is None:
        raise ValueError(f"Feature {wbs!r} not found")
    if feature.status == FeatureStatus.declined:
        raise ValueError(f"Feature {wbs} is already declined")
    text = transform_feature_status(text, wbs, FeatureStatus.declined)
    text = transform_feature_score(text, wbs, None, None)
    return transform_feature_notes(text, wbs, f"Declined ({today}): {reason}. {feature.notes}".strip())


_DECLINED_PREFIX = re.compile(r"^Declined \((\d{4}-\d{2}-\d{2})\):")


def transform_reinstate_feature(text: str, wbs: str, today: str) -> str:
    """Undo a decline: back to Idea (Value and Effort stay blank, to be scored again). The decline reason stays in the
    notes as history: "Declined (d):" becomes "Reinstated (today), declined d:"."""
    feature = next((f for f in _parse_text(text).all_features if f.wbs == wbs), None)
    if feature is None:
        raise ValueError(f"Feature {wbs!r} not found")
    if feature.status != FeatureStatus.declined:
        raise ValueError(f"Feature {wbs} is not declined")
    text = transform_feature_status(text, wbs, FeatureStatus.idea)
    notes = _DECLINED_PREFIX.sub(lambda m: f"Reinstated ({today}), declined {m.group(1)}:", feature.notes.strip())
    return transform_feature_notes(text, wbs, notes)


def transform_move_feature(text: str, wbs: str, target_prefix: str) -> tuple[str, Feature]:
    text = _normalize_corrupted_rows(text)
    row_pat = re.compile(rf"^\| {re.escape(wbs)} \|[^\n]+\|$", re.MULTILINE)
    row_m = row_pat.search(text)
    if not row_m:
        raise ValueError(f"Feature {wbs!r} not found")
    row_text = row_m.group(0)

    cells = [c.strip() for c in row_text.split("|")[1:-1]]
    if len(cells) < 3:
        raise ValueError(f"Malformed row for {wbs!r}")
    feat_name  = cells[1]
    status_str = cells[2]
    try:
        status = FeatureStatus(_normalize_status_str(status_str))
    except ValueError:
        status = FeatureStatus.planned

    # Handle both 4-col (WBS|Name|Status|Notes) and 6-col (WBS|Name|Status|Value|Effort|Notes)
    if len(cells) >= 6:
        value  = int(cells[3]) if cells[3].isdigit() else None
        effort = int(cells[4]) if cells[4].isdigit() else None
        feat_notes = cells[5] if len(cells) > 5 else ""
    else:
        value, effort = None, None
        feat_notes = cells[3] if len(cells) > 3 else ""
    created_at = cells[9].strip() if len(cells) > 9 and cells[9].strip() else None
    # Trailing Flag / Owner / UAT Confirmed columns travel with the feature.
    flagged = len(cells) > 6 and cells[6].strip().lower() in ("gap", "flagged", "true")
    owner = cells[7].strip() if len(cells) > 7 and cells[7].strip() else None
    uat = len(cells) > 8 and cells[8].strip().lower() in ("yes", "true")

    text = row_pat.sub("", text, count=1)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text, moved = transform_add_feature(text, NewFeature(
        wbs_prefix=target_prefix, name=feat_name, status=status,
        value=value, effort=effort, notes=feat_notes, owner=owner, internal=_is_internal(cells),
    ), created_at=created_at)
    if flagged:
        text = transform_feature_flagged(text, moved.wbs, True)
    if uat:
        text = transform_feature_uat(text, moved.wbs, True)
    return text, moved


# ── The first two levels of the WBS: areas (`### 1. Title`) and sub-areas (`#### 1.1 Title`) ──────────────

_SUB_TABLE_HEADER = ("| WBS | Feature | Status | Value | Effort | Notes | Flag | Owner | UAT Confirmed | Created At | Last Updated | Audience |\n"
                     "| --- | ------- | ------ | ----- | ------ | ----- | ---- | ----- | -------------- | ---------- | ------------ | -------- |")


def _structure_title(raw: str, what: str) -> str:
    title = " ".join((raw or "").split())
    if not title:
        raise ValueError(f"Every {what} needs a name.")
    if len(title) > 120:
        raise ValueError(f"{what.capitalize()} name is too long: {title[:30]}…")
    return title


def transform_structure(text: str, areas: list[dict]) -> str:
    """Rewrite the WBS skeleton of `## Features` to match `areas`, leaving every feature row untouched.

    `areas` is the whole desired structure, in order: `{"number": int | None, "title": str,
    "sub_areas": [{"prefix": str | None, "title": str}]}`. An entry with a number/prefix is an existing
    one (rename, reorder); one without is new and takes the next free code. Codes never change, so
    reordering moves headings but no feature gets a new code and no reference to it goes stale. An
    existing area or sub-area left out is removed, but only while it holds no features: the features
    must be moved or deleted first.
    """
    m = re.search(r"(^## Features\n)(.*?)(?=\n## |\Z)", text, re.DOTALL | re.MULTILINE)
    if not m:
        raise ValueError("Section '## Features' not found")
    body = m.group(2)
    tail = ""
    t = re.search(r"\n(?:[ \t]*---[ \t]*\n?)+\s*\Z", body)
    if t:
        tail, body = "\n\n---", body[:t.start()]

    l1 = list(re.finditer(r"^### (\d+)\. (.+)$", body, re.MULTILINE))
    preamble = body[:l1[0].start()] if l1 else body
    old: dict[int, dict] = {}                         # number -> {"pre": text before first sub-area, "subs": {prefix: block}}
    for i, a in enumerate(l1):
        block = body[a.end():(l1[i + 1].start() if i + 1 < len(l1) else len(body))]
        l2 = list(re.finditer(r"^#### (\d+\.\d+) (.+)$", block, re.MULTILINE))
        subs = {s.group(1): block[s.end():(l2[j + 1].start() if j + 1 < len(l2) else len(block))]
                for j, s in enumerate(l2)}
        old[int(a.group(1))] = {"pre": block[:l2[0].start()] if l2 else block, "subs": subs}

    def held(content: str, prefix: str) -> int:
        return len(re.findall(rf"^\| {re.escape(prefix)}\.\d+ \|", content, re.MULTILINE))

    keep_areas: set[int] = set()
    keep_subs: set[str] = set()
    for a in areas:
        if a.get("number") is not None:
            if a["number"] not in old:
                raise ValueError(f"Area {a['number']} no longer exists; reload the page.")
            if a["number"] in keep_areas:
                raise ValueError(f"Area {a['number']} is listed twice.")
            keep_areas.add(a["number"])
        for s in a.get("sub_areas", []):
            if s.get("prefix") is not None:
                owner = int(s["prefix"].split(".")[0])
                if s["prefix"] not in old.get(owner, {"subs": {}})["subs"]:
                    raise ValueError(f"Sub-area {s['prefix']} no longer exists; reload the page.")
                if s["prefix"] in keep_subs:
                    raise ValueError(f"Sub-area {s['prefix']} is listed twice.")
                if owner != a.get("number"):
                    raise ValueError(f"Sub-area {s['prefix']} cannot move to another area: its code would change. "
                                     "Move its features there instead.")
                keep_subs.add(s["prefix"])
    for n, info in old.items():
        for prefix, content in info["subs"].items():
            if prefix not in keep_subs and held(content, prefix):
                raise ValueError(f"Sub-area {prefix} still holds {held(content, prefix)} feature(s): "
                                 "move or delete them before removing it.")
    next_area = max(old, default=0) + 1

    blocks: list[str] = []
    for a in areas:
        title = _structure_title(a.get("title"), "area")
        number = a.get("number")
        if number is None:
            number, next_area = next_area, next_area + 1
        info = old.get(number, {"pre": "", "subs": {}})
        parts = [f"### {number}. {title}"]
        if info["pre"].strip():
            parts.append(info["pre"].strip("\n"))
        next_sub = max((int(p.split(".")[1]) for p in info["subs"]), default=0) + 1
        for s in a.get("sub_areas", []):
            stitle = _structure_title(s.get("title"), "sub-area")
            prefix = s.get("prefix")
            if prefix is None:
                prefix, next_sub = f"{number}.{next_sub}", next_sub + 1
                parts.append(f"#### {prefix} {stitle}\n\n{_SUB_TABLE_HEADER}")
            else:
                parts.append(f"#### {prefix} {stitle}" + info["subs"][prefix].rstrip("\n"))
        blocks.append("\n\n".join(parts))
    new_body = "\n\n".join(x for x in (preamble.strip("\n"), *blocks) if x) + tail
    return _replace_section(text, "Features", new_body)


def update_structure(path: Path, areas: list[dict]) -> None:
    lock = _lock_for(path)
    with lock:
        _atomic_write(path, transform_structure(path.read_text(encoding="utf-8"), areas))


def transform_renumber_sub_area(text: str, old: str, new: str) -> tuple[str, list[str]]:
    """Give a sub-area, and every feature in it, a new code: `6.3` becomes `6.1`, `6.3.2` becomes `6.1.2`.

    The new code must be unused and stay in the same area (an area's number is part of its features'
    codes, so moving a sub-area between areas is a feature move). Returns the new text and the old
    feature codes that changed, so the caller can rewrite references to them elsewhere."""
    if not re.fullmatch(r"\d+\.\d+", old) or not re.fullmatch(r"\d+\.\d+", new):
        raise ValueError("A sub-area code looks like 6.1")
    if old.split(".")[0] != new.split(".")[0]:
        raise ValueError("A sub-area keeps its area number; to put features in another area, move them.")
    if not re.search(rf"^#### {re.escape(old)} ", text, re.MULTILINE):
        raise ValueError(f"Sub-area {old!r} not found")
    if re.search(rf"^#### {re.escape(new)} ", text, re.MULTILINE):
        raise ValueError(f"Sub-area {new!r} already exists")
    changed = re.findall(rf"^\| {re.escape(old)}\.(\d+) \|", text, re.MULTILINE)
    text = re.sub(rf"^(#### ){re.escape(old)}( )", rf"\g<1>{new}\g<2>", text, flags=re.MULTILINE)
    text = re.sub(rf"^(\| ){re.escape(old)}(\.\d+ \|)", rf"\g<1>{new}\g<2>", text, flags=re.MULTILINE)
    sm = re.search(r"(^## Product Scope\n)(.*?)(?=\n## |\Z)", text, re.DOTALL | re.MULTILINE)
    if sm:      # the sub-area's Product Scope item is tagged with its code
        body = sm.group(2).replace(f"(WBS {old})", f"(WBS {new})")
        text = text[:sm.start(2)] + body + text[sm.end(2):]
    return text, [f"{old}.{n}" for n in changed]


def _feature_codes_in(text: str, prefix: str) -> list[str]:
    """The feature codes directly under sub-area `prefix`, in numeric order."""
    nums = re.findall(rf"^\| {re.escape(prefix)}\.(\d+) \|", text, re.MULTILINE)
    return [f"{prefix}.{n}" for n in sorted(int(x) for x in nums)]


def _require_sub_area(text: str, prefix: str) -> None:
    if not re.fullmatch(r"\d+\.\d+", prefix or ""):
        raise ValueError(f"A sub-area code looks like 6.1, not {prefix!r}")
    if not re.search(rf"^#### {re.escape(prefix)} ", text, re.MULTILINE):
        raise ValueError(f"Sub-area {prefix!r} not found")


def transform_move_features(text: str, wbs_list: list[str], target: str) -> tuple[str, dict[str, str]]:
    """Move several features into sub-area `target` (any area). Each gets the next free code there, in
    the order given. Returns the new text and `{old code: new code}`."""
    _require_sub_area(text, target)
    codes = list(dict.fromkeys(wbs_list))
    if not codes:
        raise ValueError("No features to move.")
    for code in codes:
        if not re.search(rf"^\| {re.escape(code)} \|", text, re.MULTILINE):
            raise ValueError(f"Feature {code!r} not found")
        if code.rsplit(".", 1)[0] == target:
            raise ValueError(f"Feature {code} is already in sub-area {target}.")
    mapping: dict[str, str] = {}
    for code in codes:
        text, moved = transform_move_feature(text, code, target)
        mapping[code] = moved.wbs
    return text, mapping


def _scope_line(section: str, prefix: str) -> re.Match | None:
    return re.search(rf"^[ \t]*-[^\n]*\(WBS {re.escape(prefix)}\)[~ \t🎆]*$\n?", section, re.MULTILINE)


def scope_item_complete(text: str, prefix: str) -> bool | None:
    """Whether the Product Scope item tagged `(WBS prefix)` is ticked; None if there is no such item."""
    for g in _parse_text(text).scope_groups:
        for it in g.items:
            if it.wbs == prefix:
                return it.complete
    return None


def transform_sync_scope_item(text: str, prefix: str) -> str:
    """Tick the sub-area's Product Scope item when every feature in it has shipped, untick it when not.
    A sub-area's item is ticked only once all of it is Live or Released (see `structure_check`)."""
    sub = next((sa for a in _parse_text(text).wbs_areas for sa in a.sub_areas if sa.wbs_prefix == prefix), None)
    if sub is None:
        return text
    active = [f for f in sub.features if f.status != FeatureStatus.declined]
    shipped = bool(active) and all(f.status in (FeatureStatus.live, FeatureStatus.released) for f in active)
    sm = re.search(r"(^## Product Scope\n)(.*?)(?=\n## |\Z)", text, re.DOTALL | re.MULTILINE)
    line = _scope_line(sm.group(2), prefix) if sm else None
    if not line or scope_item_complete(text, prefix) == shipped:
        return text
    raw = line.group(0)
    bare = raw.replace("~~", "").replace("🎆", "")
    tag = re.search(rf"\s*\(WBS {re.escape(prefix)}\)\s*$", bare)
    item = bare[:tag.start()].lstrip(" \t-").strip()
    new = (f"- ~~{item}~~ 🎆 (WBS {prefix})" if shipped else f"- {item} (WBS {prefix})") + ("\n" if raw.endswith("\n") else "")
    body = sm.group(2)[:line.start()] + new + sm.group(2)[line.end():]
    return text[:sm.start(2)] + body + text[sm.end(2):]


def transform_move_scope_item(text: str, old: str, new: str, dest_area_title: str) -> tuple[str, str]:
    """Take the Product Scope item tagged `(WBS old)` out of its group, retag it `(WBS new)` and append it to
    the scope group named `dest_area_title`. Returns the text and `moved`, `no_item` (nothing was tagged
    `old`) or `no_group` (the destination area has no scope group; the item is left where it was)."""
    from ..manifest import normalize_name
    sm = re.search(r"(^## Product Scope\n)(.*?)(?=\n## |\Z)", text, re.DOTALL | re.MULTILINE)
    if not sm:
        return text, "no_item"
    body = sm.group(2)
    line = _scope_line(body, old)
    if not line:
        return text, "no_item"
    group = next((g for g in re.finditer(r"^### ([^\n]+?)[ \t]*\n(.*?)(?=^### |\Z)", body, re.DOTALL | re.MULTILINE)
                  if normalize_name(g.group(1)) == normalize_name(dest_area_title)), None)
    if group is None:
        return text, "no_group"
    raw = line.group(0)
    complete = "~~" in raw or "🎆" in raw
    bare = raw.replace("~~", "").replace("🎆", "")
    item = re.sub(rf"\s*\(WBS {re.escape(old)}\)\s*$", "", bare).lstrip(" \t-").strip()
    new_line = f"- ~~{item}~~ 🎆 (WBS {new})" if complete else f"- {item} (WBS {new})"
    body = body[:line.start()] + body[line.end():]            # take it out first; then find the group again
    group = next(g for g in re.finditer(r"^### ([^\n]+?)[ \t]*\n(.*?)(?=^### |\Z)", body, re.DOTALL | re.MULTILINE)
                 if normalize_name(g.group(1)) == normalize_name(dest_area_title))
    content = group.group(2)
    trail = len(content) - len(content.rstrip("\n"))
    content = content.rstrip("\n") + "\n" + new_line + "\n" * max(trail, 1)
    body = body[:group.start(2)] + content + body[group.end(2):]
    return text[:sm.start(2)] + body + text[sm.end(2):], "moved"


def transform_merge_sub_area(text: str, source: str, target: str, *, fold_scope: bool = False
                             ) -> tuple[str, dict[str, str]]:
    """Retire sub-area `source`: every feature in it moves to the existing sub-area `target` (in this or
    another area) and the empty heading is removed. The Product Scope item tagged `(WBS source)` is
    dropped, or with `fold_scope` its text is appended to the item for `target`. Returns the new text and
    `{old code: new code}` so references elsewhere can follow."""
    _require_sub_area(text, source)
    _require_sub_area(text, target)
    if source == target:
        raise ValueError("A sub-area cannot be merged into itself.")
    codes = _feature_codes_in(text, source)
    mapping: dict[str, str] = {}
    if codes:
        text, mapping = transform_move_features(text, codes, target)
    areas = structure_of(text)
    for a in areas:
        a["sub_areas"] = [s for s in a["sub_areas"] if s["prefix"] != source]
    text = transform_structure(text, areas)

    sm = re.search(r"(^## Product Scope\n)(.*?)(?=\n## |\Z)", text, re.DOTALL | re.MULTILINE)
    if sm:
        body = sm.group(2)
        line = _scope_line(body, source)
        if line:
            if fold_scope:
                src_text = line.group(0).replace("~~", "").replace("🎆", "")
                src_text = re.sub(r"\s*\(WBS [\d.]+\)\s*$", "", src_text).lstrip(" \t-").strip()
            body = body[:line.start()] + body[line.end():]
            tl = _scope_line(body, target)
            if fold_scope and tl and src_text:
                raw = tl.group(0)
                tag = re.search(rf"\s*\(WBS {re.escape(target)}\)", raw)
                body = body[:tl.start()] + raw[:tag.start()].rstrip() + f"; {src_text}" + raw[tag.start():] + body[tl.end():]
            text = text[:sm.start(2)] + body + text[sm.end(2):]
    return text, mapping


def structure_of(text: str) -> list[dict]:
    """The WBS skeleton in the shape `transform_structure` takes: every area and sub-area, in file order."""
    return [{"number": a.number, "title": a.title,
             "sub_areas": [{"prefix": sa.wbs_prefix, "title": sa.title} for sa in a.sub_areas]}
            for a in _parse_text(text).wbs_areas]
