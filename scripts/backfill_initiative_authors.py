#!/usr/bin/env python3
"""Give each PROGRAM.MD initiative without an `Owner:` the author and date of the commit that added it.

    scripts/backfill_initiative_authors.py ~/trace3/program-planning            # show what would change
    scripts/backfill_initiative_authors.py ~/trace3/program-planning --write    # edit PROGRAM.MD; commit it yourself

Commits by a bot account are skipped, so those initiatives stay without an author rather than get a wrong one.
"""
import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import manifest  # noqa: E402


def first_commit(repo: Path, file: str, heading: str) -> tuple[str, str] | None:
    """(author email, date) of the earliest commit that introduced a line starting with `### name`."""
    out = subprocess.run(["git", "-C", str(repo), "log", "--reverse", "--format=%ae|%as", "-S" + heading, "--", file],
                         capture_output=True, text=True, check=True).stdout.split()
    if not out:
        return None
    email, _, day = out[0].partition("|")
    return email, day


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path, help="a clone of the program manifest repository")
    ap.add_argument("--file", default="PROGRAM.MD")
    ap.add_argument("--write", action="store_true", help="edit the file (default: only report)")
    args = ap.parse_args()
    path = args.repo / args.file
    text = path.read_text(encoding="utf-8")
    changed = 0
    for ini in manifest.parse_initiatives(text):
        if ini.owner:
            continue
        found = first_commit(args.repo, args.file, f"### {ini.name}")
        if not found or "bot" in found[0].lower():
            print(f"skipped  {ini.name}: {'no commit found' if not found else 'added by ' + found[0]}")
            continue
        print(f"{'set' if args.write else 'would set'}  {ini.name}: {found[0]} on {found[1]}")
        text = manifest.transform_update_initiative(text, ini.name, owner=found[0], created=found[1])
        changed += 1
    if args.write and changed:
        path.write_text(text, encoding="utf-8")
    print(f"{changed} initiative{'' if changed == 1 else 's'} {'updated' if args.write else 'to update'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
