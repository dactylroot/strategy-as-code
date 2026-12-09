"""`strategy` - change planning files in a member project through the shared writer.

    strategy feature status 3.1.1 live
    strategy feature notes  3.1.1 "Does X now"
    strategy feature score  3.1.1 8 [3]
    strategy feature add    3.1 "Feature name" [--status idea] [--value 8] [--effort 3] [--notes ...]
    strategy feature move   3.1.1 4.2
    strategy feature rename 3.1.1 "New name"
    strategy feature initiative 3.1.1 "Search Overhaul" [--major] [--remove]
    strategy bug add "Login times out" --severity high
    strategy bug status 12 resolved --fix 0.4.2
    strategy bug close  12 --resolved-in 0.4.2
    strategy inbox breakout ID --feature "1.1:Index API:8" [--feature ...] [--link 1.2.3 ...]   (a project defines a planning task)
    strategy initiative list [--all] [--query "words"] [--owner email]
    strategy initiative search ["words"] [--owner email]
    strategy initiative add "Search Overhaul" --major --goal "..." --success "..." --ask alpha="Index API" --ask beta
    strategy initiative set "Search Overhaul" [--minor] [--goal "..."] [--ask p=hint ...] [--publish]
    strategy initiative remove "Search Overhaul"
    strategy initiative send "Search Overhaul" [--only alpha] [--ordered]
    strategy deps funnel [--up] [--depth 2]
    strategy pr -p funnel            (open or refresh the pull request for a branch-mode project)

Every command is one commit pushed to the project's planning target (see
`app.writer.edit`); nothing is edited in the caller's working tree, so it is
safe to run from a feature branch. `initiative` commands change the program
manifest's Initiatives section instead (the manifest repository when
PROGRAM_MANIFEST_REPO is set, else the PROGRAM.MD file found as below). The program manifest comes from --manifest
(a path, or the URL of the repository holding PROGRAM.MD), $STRATEGY_MANIFEST, or the nearest PROGRAM.MD at or
below a parent of the current directory. With none of these the repository is standalone: edit its files directly.
Pass --chart to regenerate docs/wbs.* in the same commit; it is off by default.
"""
from __future__ import annotations
import argparse
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from . import inbox as _inbox
from . import manifest as _manifest
from . import overview, program_drafts, scope
from . import pullrequest, releases
from .forge import get_forge
from .manifest import MAX_DEPTH, ManifestError, walk
from .models import BugCreate, BugSeverity, BugStatus, BugUpdate, FeatureStatus, NewFeature
from .parsers import about as about_parser
from .parsers import bugs as bugs_parser
from .parsers import product as product_parser
from .program_manifest import edit_manifest
from .registry import Registry, RegistryError
from .writer import Actor, edit

_FEATURE_STATUSES = {"idea": FeatureStatus.idea, "in-progress": FeatureStatus.in_progress,
                     "live": FeatureStatus.live, "released": FeatureStatus.released}
_BUG_STATUSES = {"open": BugStatus.open, "investigating": BugStatus.investigating,
                 "resolved": BugStatus.resolved}
_SEVERITIES = {s.value.lower(): s for s in BugSeverity}


class CliError(Exception):
    pass


def find_manifest(explicit: str | None, start: Path | None = None) -> Path:
    candidate = explicit or os.environ.get("STRATEGY_MANIFEST")
    if candidate:
        p = Path(candidate).expanduser()
        if p.is_dir():
            p = p / "PROGRAM.MD"
        if not p.is_file():
            raise CliError(f"manifest not found: {p}")
        return p
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        # a clone of the program repository beside the projects: <parent>/program-planning/PROGRAM.MD
        for rel in ("PROGRAM.MD", "program/PROGRAM.MD", "program-planning/PROGRAM.MD"):
            if (d / rel).is_file():
                return d / rel
    raise CliError("no PROGRAM.MD found. If this project belongs to a program, pass --manifest <path or repository URL> "
                   "and -p <project key>; otherwise it is standalone: edit PRODUCT.MD and BUGS.MD directly")


def _is_repo(candidate: str) -> bool:
    """A manifest given as a repository to clone rather than a file: a URL, or an scp-style `host:path`
    that is not a local path."""
    if _manifest._is_url(candidate):
        return True
    return (re.match(r"^[\w.-]+:[^/\\]", candidate) is not None
            and not Path(candidate).expanduser().exists() and not re.match(r"^[A-Za-z]:[\\/]", candidate))


def _repo_cache(repo: str) -> Path:
    """Each manifest repository gets its own cache folder, so two programs with a project key in common
    never share a clone."""
    from .registry import default_cache_dir
    slug = re.sub(r"[^\w.-]+", "_", _manifest.repo_identity(repo).split("#")[0]).strip("_")
    return default_cache_dir() / "programs" / slug


def open_registry(explicit: str | None) -> Registry:
    """The program named by --manifest or $STRATEGY_MANIFEST (a file, a folder, or a repository URL),
    else the nearest PROGRAM.MD."""
    candidate = explicit or os.environ.get("STRATEGY_MANIFEST")
    if candidate and _is_repo(candidate):
        from .config import settings
        try:
            return Registry.from_manifest_repo(candidate, settings.program_manifest_path, settings.program_manifest_branch,
                                               cache_dir=_repo_cache(candidate), nested_depth=settings.program_nested_depth)
        except (RegistryError, ManifestError) as exc:
            raise CliError(f"cannot read the manifest from {candidate}: {exc}") from exc
    return Registry.from_manifest(find_manifest(explicit))


def _git_config(key: str) -> str:
    out = subprocess.run(["git", "config", key], capture_output=True, text=True)
    return out.stdout.strip()


def resolve_actor() -> Actor:
    raw = os.environ.get("STRATEGY_ACTOR", "")  # "Name <email>"
    if "<" in raw and raw.endswith(">"):
        name, _, email = raw[:-1].partition("<")
        return Actor(name.strip(), email.strip())
    name, email = _git_config("user.name"), _git_config("user.email")
    if not (name and email):
        raise CliError("cannot tell who is writing: set STRATEGY_ACTOR='Name <email>' or git user.name/email")
    return Actor(name, email)


_SKILL_DIRS = (".opencode/skills", ".claude/skills", ".agents/skills")
_HOME_SKILL_DIRS = (".config/opencode/skills", ".claude/skills", ".agents/skills")


def _find_gen_wbs() -> Path:
    here = Path(__file__).resolve().parent.parent
    candidates = [os.environ.get("GEN_WBS_SCRIPT")]
    candidates += [Path.home() / d / "program-strategy/scripts/gen_wbs.py" for d in _HOME_SKILL_DIRS]
    candidates += [here / d / "program-strategy/scripts/gen_wbs.py" for d in _SKILL_DIRS]
    for p in candidates:
        if p and Path(p).is_file():
            return Path(p)
    raise CliError("gen_wbs.py not found (set GEN_WBS_SCRIPT)")


def _run_chart(planning_root: Path) -> None:
    script = _find_gen_wbs()
    (planning_root / "docs").mkdir(exist_ok=True)
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                            env={**os.environ, "PROJECT_DIR": str(planning_root)})
    if result.returncode != 0:
        raise CliError(f"chart generation failed: {(result.stderr or result.stdout).strip()[-300:]}")


def _pick_project(reg: Registry, key: str | None) -> str:
    key = key or os.environ.get("STRATEGY_PROJECT")
    if key:
        if key not in reg:
            raise CliError(f"unknown project {key!r}; known: {', '.join(reg.keys())}")
        return key
    if len(reg.keys()) == 1:
        return reg.keys()[0]
    raise CliError(f"several projects in the manifest; pass --project ({', '.join(reg.keys())})")


def _merge_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--into", required=True, metavar="PREFIX", help="the sub-area that receives the features, e.g. 2.1")
    p.add_argument("--fold-scope", action="store_true",
                   help="append the retired sub-area's Product Scope item to the target's (default: drop it)")
    p.add_argument("--dry-run", action="store_true", help="show what would change; write nothing")


Edit = tuple[str, Callable[[str], str], bool]   # (planning file, text transform, must exist)


def _apply(reg: Registry, key: str, edits: list[Edit], message: str | Callable[[], str],
           actor: Actor, chart: bool, post: Callable[[Path, object, dict[str, str]], None] | None = None):
    """One commit that applies every edit to the planning files of project `key`. `post(checkout, spec, before)` runs after the edits, in the
    same commit, with the text each edited file had before them."""
    spec = reg.get(key).spec

    def fn(checkout: Path) -> None:
        before: dict[str, str] = {}
        for filename, text_fn, required in edits:
            target = checkout / spec.planning_file(filename)
            if not target.is_file():
                if required:
                    raise CliError(f"{key}: {spec.planning_file(filename)} does not exist")
                continue
            original = target.read_text(encoding="utf-8")
            before[filename] = original
            updated = text_fn(original)
            if updated != original:
                target.write_text(updated, encoding="utf-8")
        if post:
            post(checkout, spec, before)
        if chart:
            _run_chart(checkout / spec.planning_dir)

    return edit(reg, key, fn, message, actor)


def _score_arg(text: str):
    """A score column value: an integer, or '' / '-' to clear the column."""
    if text.strip() in ("", "-"):
        return None
    return int(text)


def _check_text(label: str, value: str, *, single_line: bool = False) -> None:
    if "|" in value:
        raise CliError(f"{label} cannot contain '|' (it would split the table row)")
    if single_line and len(value.splitlines()) > 1:
        raise CliError(f"{label} must be a single line")


def _mentions(text: str, wbs: str) -> int:
    return len(re.findall(rf"(?<![\w.]){re.escape(wbs)}(?![\w.])", text))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="strategy", description=__doc__.split("\n\n")[0])
    p.add_argument("--manifest", help="PROGRAM.MD: a path (file or folder) or the URL of the repository holding it")
    p.add_argument("--project", "-p", help="project key from the manifest")
    p.add_argument("--message", "-m", help="commit message (default: describes the change)")
    p.add_argument("--chart", action="store_true", help="also regenerate docs/wbs.* in the same commit")
    top = p.add_subparsers(dest="resource", required=True)

    feature = top.add_parser("feature").add_subparsers(dest="action", required=True)
    s = feature.add_parser("status"); s.add_argument("wbs"); s.add_argument("status", choices=list(_FEATURE_STATUSES))
    s.add_argument("--uat-approved", action="store_true",
                   help="required for 'released': confirms a human signed off in UAT")
    s.add_argument("--summary", help="released: what this feature means for users, one line (the changelog bullet; default: the feature name)")
    s.add_argument("--headline", help="released: what changed for users that justifies a minor or major release (required when the release is one)")
    s.add_argument("--minor", dest="tier", action="store_const", const="minor", help="released: make today's release at least a minor one")
    s.add_argument("--major", dest="tier", action="store_const", const="major", help="released: make today's release a major one")
    s.add_argument("--no-changelog", action="store_true", help="released: an internal change with nothing for users, so it adds no changelog entry and no version")
    fa = feature.add_parser("add", help="add a feature under a sub-area; the next WBS code is assigned")
    fa.add_argument("prefix", help="sub-area WBS prefix, e.g. 3.1"); fa.add_argument("name")
    fa.add_argument("--status", choices=["idea", "in-progress"], default="idea")
    fa.add_argument("--value", type=int); fa.add_argument("--effort", type=int)
    fa.add_argument("--notes", default=""); fa.add_argument("--owner")
    fa.add_argument("--internal", action="store_true",
                    help="technical work users never see: hidden from contributors, and its release adds no changelog entry")
    au = feature.add_parser("audience", help="mark a feature internal (hidden from contributors and the changelog) or user-facing")
    au.add_argument("wbs"); au.add_argument("audience", choices=["internal", "user"])
    fm = feature.add_parser("move", help="move a feature to another sub-area (it gets a new WBS code)")
    fm.add_argument("wbs"); fm.add_argument("target_prefix")
    n = feature.add_parser("notes"); n.add_argument("wbs"); n.add_argument("text")
    rn = feature.add_parser("rename", help="change a feature's name; its WBS code and everything that cites the code are untouched")
    rn.add_argument("wbs"); rn.add_argument("name")
    fi = feature.add_parser("initiative", help="list a feature under an existing initiative in ABOUT.MD (--create to start one); --remove takes it out")
    fi.add_argument("wbs"); fi.add_argument("name", help="initiative name")
    fi.add_argument("--minor", dest="kind", action="store_const", const="minor", default="minor",
                    help="size of the initiative if it has to be created (default)")
    fi.add_argument("--major", dest="kind", action="store_const", const="major", help="create it as Major if it does not exist")
    fi.add_argument("--remove", action="store_true", help="take the feature out of the initiative instead")
    fi.add_argument("--create", action="store_true",
                    help="start the initiative in this project's ABOUT.MD when neither the project nor the program has it")
    fi.add_argument("--headline", help="what changed for users: records the initiative as complete when this change leaves it complete")
    dc = feature.add_parser("decline", help="retire a feature: nothing to build; kept in the table, out of every progress count")
    dc.add_argument("wbs"); dc.add_argument("--reason", required=True, help="why, and what covers it instead (becomes the start of its notes)")
    dc.add_argument("--headline", help="what changed for users, when this decline completes an initiative (its release is minor or major)")
    ri = feature.add_parser("reinstate", help="undo a decline: back to Idea, unscored; the decline reason stays in the notes")
    ri.add_argument("wbs")
    sc = feature.add_parser("score"); sc.add_argument("wbs"); sc.add_argument("value", type=_score_arg, help="1-10, or '' / '-' to clear")
    sc.add_argument("effort", type=_score_arg, nargs="?", help="1-10, or '' / '-' to clear")

    ib = top.add_parser("inbox").add_subparsers(dest="action", required=True)
    ib.add_parser("list").add_argument("--all", action="store_true", help="include archived items")
    sub = ib.add_parser("submit"); sub.add_argument("type", choices=list(_inbox.KINDS)); sub.add_argument("title")
    sub.add_argument("--body", default=""); sub.add_argument("--severity"); sub.add_argument("--wbs")
    sub.add_argument("--as", dest="submitter", help="submitter name (default: the actor)")
    pr = ib.add_parser("promote"); pr.add_argument("id")
    pr.add_argument("--prefix", help="WBS sub-area for a feature request, e.g. 1.2"); pr.add_argument("--value", type=int)
    dc = ib.add_parser("decline"); dc.add_argument("id"); dc.add_argument("--reason", required=True)
    du = ib.add_parser("duplicate"); du.add_argument("id"); du.add_argument("--of", required=True, help="existing bug id or WBS")
    ib.add_parser("sweep", help="archive items untriaged for %d days" % _inbox.ARCHIVE_DAYS)

    st = top.add_parser("structure", help="the first two WBS levels (areas and sub-areas) and the Product Scope summary of them").add_subparsers(dest="action", required=True)
    st.add_parser("show", help="list the areas and sub-areas with their feature counts")
    st.add_parser("check", help="report where Product Scope has drifted from the WBS; exit status 1 if it has")
    sa = st.add_parser("area", help="add, rename, remove or merge a WBS area").add_subparsers(dest="verb", required=True)
    x = sa.add_parser("add"); x.add_argument("title")
    x = sa.add_parser("rename"); x.add_argument("number", type=int); x.add_argument("title")
    x = sa.add_parser("remove"); x.add_argument("number", type=int)
    x = sa.add_parser("merge", help="retire an area: move all its features into one sub-area of another area, then remove it")
    x.add_argument("number", type=int); _merge_options(x)
    ss = st.add_parser("sub", help="add, rename, remove or merge a WBS sub-area").add_subparsers(dest="verb", required=True)
    x = ss.add_parser("add"); x.add_argument("area", type=int); x.add_argument("title")
    x = ss.add_parser("rename"); x.add_argument("prefix"); x.add_argument("title")
    x = ss.add_parser("remove"); x.add_argument("prefix")
    x = ss.add_parser("move", help="move a sub-area, with its features and scope item, under another area (it gets a new code there)")
    x.add_argument("prefix"); x.add_argument("--to-area", type=int, required=True, metavar="N", help="the area to move it under")
    x.add_argument("--dry-run", action="store_true", help="show what would change; write nothing")
    x = ss.add_parser("merge", help="retire a sub-area: move all its features into another sub-area (any area), then remove it")
    x.add_argument("prefix"); _merge_options(x)
    x = st.add_parser("move", help="move chosen features into a sub-area (any area); they get new codes there")
    x.add_argument("wbs", nargs="+"); x.add_argument("--into", required=True, metavar="PREFIX", help="the target sub-area, e.g. 2.1")
    x.add_argument("--dry-run", action="store_true", help="show what would change; write nothing")
    x = st.add_parser("renumber", help="give a sub-area a new code in its area (6.3 -> 6.1); its features and the references to them follow")
    x.add_argument("old"); x.add_argument("new")
    top.add_parser("pr", help="open, or refresh, the pull request from the project's planning branch to its default branch")

    bo = ib.add_parser("breakout", help="define a program initiative's planning task: add features and list them under the initiative")
    bo.add_argument("id")
    bo.add_argument("--feature", action="append", default=[], metavar="PREFIX:NAME[:VALUE]",
                    help="a feature to add under WBS sub-area PREFIX (repeatable), e.g. 1.1:'Index API':8")
    bo.add_argument("--link", action="append", default=[], metavar="WBS",
                    help="a feature this project already has, to list under the initiative (repeatable)")

    ini = top.add_parser("initiative", help="program initiatives in the manifest").add_subparsers(dest="action", required=True)
    ic = ini.add_parser("complete", help="record a project initiative whose features are all done as complete in ABOUT.MD's changelog "
                                         "(for one completed without a release or decline); needs -p")
    ic.add_argument("name", help="initiative name in the project's ABOUT.MD")
    ic.add_argument("--headline", help="what changed for users (needed when the release is minor or major)")
    il = ini.add_parser("list")
    il.add_argument("--all", action="store_true", help="include completed initiatives")
    il.add_argument("--local", action="store_true",
                    help="include initiatives found only in a project's ABOUT.MD (not declared in PROGRAM.MD)")
    il.add_argument("--query", "-q", help="keep initiatives matching every word, in their own text or a member feature's")
    il.add_argument("--owner", help="keep initiatives this email (part of it) wrote or holds a feature in")
    se = ini.add_parser("search", help="search initiatives, features, open bugs and inbox items; closed bugs are not searched")
    se.add_argument("query", nargs="?", default="", help="every word must match")
    se.add_argument("--owner", help="part of the feature owner, bug owner, inbox submitter or initiative author email")
    for verb in ("add", "set"):
        ip = ini.add_parser(verb, help="create an initiative" if verb == "add" else "change the given parts of an initiative")
        ip.add_argument("name")
        size = ip.add_mutually_exclusive_group()
        size.add_argument("--major", dest="kind", action="store_const", const="major")
        size.add_argument("--minor", dest="kind", action="store_const", const="minor")
        ip.add_argument("--goal"); ip.add_argument("--success")
        if verb == "set":
            ip.add_argument("--owner", help="hand the initiative to another author (the created date stays)")
        ip.add_argument("--ask", action="append", metavar="PROJECT[=HINT]",
                        help="ask a project to plan its part (repeatable; with 'set' replaces every ask)")
        ip.add_argument("--member", action="append", metavar="PROJECT:WBS", help="a feature in the initiative (repeatable)")
        ip.add_argument("--alias", action="append", metavar="NAME", help="another name that means this initiative")
        ip.add_argument("--not", dest="excludes", action="append", metavar="PROJECT",
                        help="keep this project's same-named initiative separate")
        if verb == "add":
            ip.add_argument("--publish", action="store_true", help="not a draft: the initiative is already planned")
        else:
            ip.add_argument("--draft", dest="draft", action="store_const", const=True, default=None)
            ip.add_argument("--publish", dest="draft", action="store_const", const=False)
            ip.add_argument("--clear-asks", action="store_true")
    ini.add_parser("remove").add_argument("name")
    isend = ini.add_parser("send", help="file each ask's planning task in its project's inbox")
    isend.add_argument("name"); isend.add_argument("--only", action="append", metavar="PROJECT")
    isend.add_argument("--ordered", action="store_true", help="hold an ask until the projects it depends on have defined theirs")

    dp = top.add_parser("deps", help="list the projects a project depends on (--up: that depend on it), depth-first")
    dp.add_argument("project"); dp.add_argument("--up", action="store_true")
    dp.add_argument("--depth", type=int, default=MAX_DEPTH, help=f"levels to follow, at most {MAX_DEPTH}")

    sy = top.add_parser("sync", help="the planning branch's merge of the default branch").add_subparsers(dest="action", required=True)
    sy.add_parser("resolve", help="merge the default branch into a stuck planning branch, keeping the planning side where they conflict; lists what was left out")

    md = top.add_parser("merge-driver").add_subparsers(dest="action", required=True)
    mi = md.add_parser("install", help="register the field-level merge driver in the current git repository")
    mi.add_argument("--repo", default=".")

    bug = top.add_parser("bug").add_subparsers(dest="action", required=True)
    a = bug.add_parser("add"); a.add_argument("title"); a.add_argument("--severity", choices=list(_SEVERITIES), default="medium")
    a.add_argument("--notes", default=""); a.add_argument("--wbs"); a.add_argument("--owner")
    st = bug.add_parser("status"); st.add_argument("id", type=int); st.add_argument("status", choices=list(_BUG_STATUSES))
    st.add_argument("--fix", dest="fix_version"); st.add_argument("--notes")
    c = bug.add_parser("close"); c.add_argument("id", type=int); c.add_argument("--resolved-in", default="")
    return p


DRIVER_NAME = "strategy-rows"
_ATTRIBUTES = ("PRODUCT.MD", "BUGS.MD", "ABOUT.MD")


def install_merge_driver(repo: Path) -> str:
    """Point git at the field-level merge driver for PRODUCT.MD, BUGS.MD and ABOUT.MD.

    The git config is local to the clone (each developer runs this once); the
    .gitattributes lines are committed so the file names are tracked with the code.
    """
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=repo, capture_output=True, text=True)
    if top.returncode != 0:
        raise CliError(f"{repo} is not inside a git repository")
    root = Path(top.stdout.strip())
    driver = Path(__file__).resolve().with_name("mergedriver.py")
    command = f'"{sys.executable}" "{driver}" %O %A %B %P'
    for key, value in ((f"merge.{DRIVER_NAME}.name", "Field-level merge for strategy-as-code tables"),
                       (f"merge.{DRIVER_NAME}.driver", command)):
        subprocess.run(["git", "config", "--local", key, value], cwd=root, check=True)
    attrs = root / ".gitattributes"
    existing = attrs.read_text(encoding="utf-8") if attrs.exists() else ""
    missing = [f"{name} merge={DRIVER_NAME}" for name in _ATTRIBUTES
               if f"{name} merge={DRIVER_NAME}" not in existing]
    if missing:
        sep = "" if not existing or existing.endswith("\n") else "\n"
        attrs.write_text(existing + sep + "\n".join(missing) + "\n", encoding="utf-8")
    return (f"merge driver '{DRIVER_NAME}' configured in {root}"
            + (f"; added {len(missing)} line(s) to .gitattributes (commit it)" if missing else "; .gitattributes already set"))


def _run_deps(reg: Registry, args: argparse.Namespace) -> str:
    reg.expand()
    visits = walk(reg.specs(), args.project, "up" if args.up else "down", args.depth)
    lines = []
    for v in visits:
        note = " (already listed above)" if v.repeat else f" (more beyond {args.depth} levels)" if v.truncated else ""
        lines.append(f"{'  ' * v.depth}{v.key}{note}")
    return "\n".join(lines)


def _program_registry(args: argparse.Namespace) -> Registry:
    """The program whose manifest `initiative` commands change: an explicit --manifest or $STRATEGY_MANIFEST
    (a file), else the manifest repository ($PROGRAM_MANIFEST_REPO, as the service uses), else the nearest PROGRAM.MD."""
    from .config import settings
    if not (args.manifest or os.environ.get("STRATEGY_MANIFEST")) and settings.program_manifest_repo:
        reg = Registry.from_manifest_repo(settings.program_manifest_repo, settings.program_manifest_path,
                                          settings.program_manifest_branch, nested_depth=settings.program_nested_depth)
    else:
        reg = open_registry(args.manifest)
    reg.expand()
    return reg


def _refuse_tracked_file(reg: Registry) -> None:
    """A manifest given as a file is written in place, with no commit and no push. When git tracks that
    file it is a clone of the manifest repository, and an in-place write would never reach anyone else:
    refuse, and name the repository to pass instead, so the change is a commit by the actor."""
    if reg.manifest_project is not None or reg.manifest_path is None:
        return
    path = Path(reg.manifest_path).resolve()
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=path.parent,
                             capture_output=True, text=True)
    if tracked.returncode != 0:
        return
    remotes = subprocess.run(["git", "remote"], cwd=path.parent, capture_output=True, text=True).stdout.split()
    remote = "origin" if "origin" in remotes else (remotes[0] if remotes else "")
    url = subprocess.run(["git", "config", "--get", f"remote.{remote}.url"], cwd=path.parent,
                         capture_output=True, text=True).stdout.strip() if remote else ""
    where = f"--manifest {url}" if url else "--manifest <the URL of the repository holding it>"
    raise CliError(f"{path} is a file in a git clone; writing it here would not reach the program. "
                   f"Pass {where} to commit and push the change to the manifest repository")


def _parse_asks(values: list[str]) -> list[tuple[str, str]]:
    out = []
    for v in values:
        project, _, hint = v.partition("=")
        out.append((project.strip(), hint.strip()))
    return out


def _parse_members(values: list[str]) -> list[tuple[str, str]]:
    out = []
    for v in values:
        project, sep, wbs = v.partition(":")
        if not sep or not wbs.strip():
            raise CliError(f"--member wants PROJECT:WBS, got {v!r}")
        out.append((project.strip(), wbs.strip()))
    return out


def _check_known(reg: Registry, args: argparse.Namespace, asks, members) -> None:
    named = {p for p, _ in asks} | {p for p, _ in members} | set(args.excludes or [])
    unknown = sorted(named - set(reg.keys()))
    if unknown:
        raise CliError(f"unknown project(s): {', '.join(unknown)}; known: {', '.join(reg.keys())}")


def _where(written) -> str:
    return (f"{written.branch} @ {written.sha[:7]}" if written.versioned else "written to the manifest file, not versioned") \
        if written.changed else "no change"


def _run_initiative(args: argparse.Namespace) -> str:
    reg = _program_registry(args)
    if args.action == "list":
        scope.set_registry(reg)
        rows = overview.summarize_all()
        views, error = overview.unified_initiatives(rows)
        if error:
            raise CliError(f"program initiatives could not be read: {error}")
        searching = bool(args.query or args.owner)
        if searching:
            hit = {i["name"] for i in overview.run_search(overview.search_index(rows, views), args.query or "", args.owner or "")["initiatives"]}
            views = [v for v in views if v.name in hit]
        lines = []
        for v in views:
            if v.status == "Complete" and not (args.all or searching):
                continue
            if not v.declared and not (args.local or searching):
                continue
            progress = "draft" if v.status == "Draft" else f"{v.done}/{v.total}"
            lines.append(f"{v.name} ({v.kind})  {v.status}  {progress}" + (f"  by {v.owner}" if v.owner else "")
                         + ("" if v.declared else f"  [{', '.join(v.merged_from)} roadmap only]"))
            lines += [f"    asked {a['project']}: {a['state']}" + (f"  {a['text']}" if a["text"] else "") for a in v.asks]
            if v.pending:
                lines.append(f"    requirements pending: {', '.join(v.pending)}")
        return "\n".join(lines) or "no initiatives in progress"
    if args.action == "search":
        scope.set_registry(reg)
        rows = overview.summarize_all()
        views, error = overview.unified_initiatives(rows)
        if error:
            raise CliError(f"program initiatives could not be read: {error}")
        found = overview.run_search(overview.search_index(rows, views), args.query, args.owner or "")
        lines = [f"initiative  {i['name']}  {i['status']}" + (f"  by {i['owner']}" if i["owner"] else "")
                 + "".join(f"\n    {m['project']}:{m['wbs']}  {m['name']}" + (f"  {m['owner']}" if m["owner"] else "") for m in i["members"])
                 for i in found["initiatives"]]
        lines += [f"{r['kind']:<10}  {r['project']}:{r['ref']}  {r['title']}  [{r['state']}]" + (f"  {r['owner']}" if r["owner"] else "")
                  + (f"  in {r['initiative']}" if r["initiative"] else "") for r in found["records"]]
        return "\n".join(lines) or "no matches"
    actor = resolve_actor()
    msg = args.message
    if args.action == "send":
        scope.set_registry(reg)
        try:
            results = program_drafts.send(reg, args.name, args.only, args.ordered, actor)
        except program_drafts.DraftError as exc:
            raise CliError(str(exc)) from exc
        lines = [f"  {r['project']}: " + ("sent" if r["sent"] else f"failed: {r['error']}" if r["error"] else f"skipped, {r['skipped']}")
                 for r in results]
        if any(r["error"] for r in results):
            raise CliError("not every ask was sent:\n" + "\n".join(lines))
        return f"{args.name}:\n" + "\n".join(lines)
    _refuse_tracked_file(reg)
    if args.action == "remove":
        written = edit_manifest(reg, lambda t: _manifest.transform_remove_initiative(t, args.name),
                                msg or f"initiative removed: {args.name}", actor)
        return f"initiative {args.name} removed ({_where(written)})"
    asks = None if args.ask is None and not getattr(args, "clear_asks", False) else _parse_asks(args.ask or [])
    members = None if args.member is None else _parse_members(args.member)
    _check_known(reg, args, asks or [], members or [])
    if args.action == "add":
        transform = lambda t: _manifest.transform_add_initiative(   # noqa: E731
            t, args.name, kind=args.kind or "minor", members=members or [], aliases=args.alias or [],
            excludes=args.excludes or [], draft=not args.publish, goal=args.goal or "", success=args.success or "",
            asks=asks or [], owner=actor.email)
        verb = "added"
    else:
        transform = lambda t: _manifest.transform_update_initiative(   # noqa: E731
            t, args.name, kind=args.kind, members=members, aliases=args.alias, excludes=args.excludes,
            draft=args.draft, goal=args.goal, success=args.success, asks=asks, owner=args.owner)
        verb = "updated"
    written = edit_manifest(reg, transform, msg or f"initiative {verb}: {args.name}", actor)
    return f"initiative {args.name} {verb} ({_where(written)})"


def _parse_feature(spec: str) -> NewFeature:
    prefix, sep, rest = spec.partition(":")
    if not sep or not rest.strip():
        raise CliError(f"--feature wants PREFIX:NAME[:VALUE], got {spec!r}")
    name, _, tail = rest.rpartition(":")
    value = None
    if name and tail.strip().isdigit():
        value = int(tail)
    else:
        name = rest
    _check_text("feature name", name, single_line=True)
    return NewFeature(wbs_prefix=prefix.strip(), name=name.strip(), value=value)


def _run_sync_resolve(reg: Registry, key: str, actor: Actor) -> str:
    from . import sync_resolve
    try:
        result = sync_resolve.keep_planning(reg, key, actor)
    except RegistryError as exc:
        raise CliError(str(exc)) from exc
    if not result.merged:
        return f"{key}: the default branch merges cleanly; nothing to resolve"
    lines = [f"{key}: merged @ {result.sha[:7]}, kept the planning side in {', '.join(result.files)}"]
    for path, lost in result.dropped.items():
        lines.append(f"  left out of {path}:")
        lines += [f"    {line}" for line in lost]
    if not result.dropped:
        lines.append("  nothing was left out")
    return "\n".join(lines)


def _run_pr(reg: Registry, key: str) -> str:
    project = reg.refresh(key)
    if project.spec.mode != "branch":
        raise CliError(f"{key} is in {project.spec.mode} mode; only branch-mode projects have a planning branch to propose")
    if not os.environ.get("GIT_TOKEN"):
        raise CliError("set GIT_TOKEN (a token that can open pull requests) to talk to the forge")
    forge = get_forge()
    if pullrequest.repo_ref(project.spec.repo) is None:
        raise CliError(f"{key}: {project.spec.repo} is not a {forge.host} repository")
    with project.locked():
        base = project.default_branch()
        commits = pullrequest.waiting(project, base)
    pr = pullrequest.ensure_pull_request(project, base, commits)
    if pr is None:
        return f"{key}: nothing waiting on {project.target_branch}, no pull request opened"
    return f"{key}: {'opened' if pr.created else 'refreshed'} pull request #{pr.number}: {pr.url}"


def _declared_names(reg: Registry, args: argparse.Namespace) -> set[str]:
    """Normalized names and aliases of the initiatives declared in the program manifest: the local one `reg` was built from,
    and the manifest repository the `initiative` commands write to, which a local clone can lag. One that cannot be read
    adds nothing: the check these feed only widens what is allowed."""
    names: set[str] = set()
    sources = [lambda: reg.initiatives(), lambda: _program_registry(args).initiatives()]
    for read in sources:
        try:
            for ini in read():
                names |= {about_parser.normalize_name(n) for n in (ini.name, *ini.aliases)}
        except Exception:
            pass
    return names


def run(args: argparse.Namespace) -> str:
    if args.resource == "merge-driver":
        return install_merge_driver(Path(args.repo))
    if args.resource == "deps":
        return _run_deps(open_registry(args.manifest), args)
    if args.resource == "initiative" and args.action != "complete":
        return _run_initiative(args)
    reg = open_registry(args.manifest)
    reg.expand()
    key = _pick_project(reg, args.project)
    if args.resource == "pr":
        return _run_pr(reg, key)
    actor = resolve_actor()
    if args.resource == "initiative":
        return _run_complete(reg, key, actor, args)
    if args.resource == "sync":
        return _run_sync_resolve(reg, key, actor)
    if args.resource == "inbox":
        return _run_inbox(reg, key, actor, args)
    if args.resource == "structure":
        return _run_structure(reg, key, actor, args)
    msg = args.message
    chart = args.chart

    notes: list[str] = []          # extra lines for the caller; refilled on every attempt
    post = None                    # a hook run in the same commit after the edits (a release's ABOUT.MD entry)
    label = lambda: summary        # noqa: E731 - message is read after the edit has run

    if args.resource == "feature":
        if args.action == "status":
            if args.status == "released" and not args.uat_approved:
                raise CliError("'released' is the human UAT sign-off step; pass --uat-approved to confirm it")
            status = _FEATURE_STATUSES[args.status]
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_feature_status(t, args.wbs, status), True)]
            summary = f"feature {args.wbs} -> {status.value}"
            if status == FeatureStatus.released and not args.no_changelog:
                def post(checkout: Path, spec, before: dict[str, str]) -> None:
                    notes[:] = [n for n in notes if not n.startswith("release ")]
                    about_path = checkout / spec.planning_file("ABOUT.MD")
                    about_text = about_path.read_text(encoding="utf-8") if about_path.is_file() else ""
                    try:
                        result = releases.release_in_texts(
                            before["PRODUCT.MD"], (checkout / spec.planning_file("PRODUCT.MD")).read_text(encoding="utf-8"), about_text, args.wbs,
                            summary=args.summary, headline=args.headline, tier=args.tier)
                    except releases.ReleaseError as e:
                        raise CliError(str(e)) from None
                    if result is None:
                        return
                    about_path.write_text(result.text, encoding="utf-8")
                    done = f"; completes {', '.join(result.completes)}" if result.completes else ""
                    notes.append(f"release {result.version} ({result.tier}{done}): ABOUT.MD changelog updated")
        elif args.action == "notes":
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_feature_notes(t, args.wbs, args.text), True)]
            summary = f"feature {args.wbs} notes updated"
        elif args.action == "rename":
            _check_text("feature name", args.name, single_line=True)
            new_name = args.name.strip()
            if not new_name:
                raise CliError("feature name cannot be empty")
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_feature_name(t, args.wbs, new_name), True)]
            summary = f"feature {args.wbs} renamed: {new_name}"
        elif args.action == "initiative":
            def check_exists(text: str) -> str:
                if product_parser.get_feature_status(text, args.wbs) is None:
                    raise CliError(f"{key}: no feature {args.wbs} in PRODUCT.MD")
                return text

            def assign(text: str) -> str:
                same = about_parser.normalize_name
                others = [i.name for i in about_parser._parse_text(text).initiatives
                          if args.wbs in i.items and same(i.name) != same(args.name)]
                notes[:] = [f"{args.wbs} is also listed under: {', '.join(others)}"] if others and not args.remove else []
                if args.remove:
                    try:
                        return about_parser.transform_remove_from_initiative(text, args.name, args.wbs)
                    except ValueError as e:
                        raise CliError(str(e))
                known = {same(i.name) for i in about_parser._parse_text(text).initiatives}
                if same(args.name) not in known and not args.create:
                    known |= _declared_names(reg, args)
                if same(args.name) not in known and not args.create:
                    raise CliError(f"no initiative named {args.name!r} in {key}'s ABOUT.MD or the program manifest. "
                                   "An initiative is a stakeholder-facing outcome; group internal work by WBS sub-area instead. "
                                   "Pass --create to start a new project initiative anyway")
                return about_parser.transform_add_to_initiative(text, args.name, args.kind, [args.wbs])

            edits = [("PRODUCT.MD", check_exists, True), ("ABOUT.MD", assign, True)]
            summary = (f"feature {args.wbs} removed from initiative {args.name}" if args.remove
                       else f"feature {args.wbs} added to initiative {args.name}")

            def post(checkout: Path, spec, before: dict[str, str]) -> None:
                # adding finished features, or removing the last open one, can complete it without a release or decline
                notes[:] = [n for n in notes if not n.startswith(("release ", "initiative "))]
                about_path = checkout / spec.planning_file("ABOUT.MD")
                about_text = about_path.read_text(encoding="utf-8")
                product_text = (checkout / spec.planning_file("PRODUCT.MD")).read_text(encoding="utf-8")
                if not args.headline:
                    note = releases.completion_note(about_text, product_text, [args.name])
                    if note:
                        notes.append(f"initiative {note}")
                    return
                try:
                    result = releases.record_completion(about_text, product_parser._parse_text(product_text), [args.name],
                                                        headline=args.headline)
                except releases.ReleaseError as e:
                    raise CliError(f"--headline was given but {e}") from None
                about_path.write_text(result.text, encoding="utf-8")
                notes.append(f"release {result.version} ({result.tier}; completes {', '.join(result.completes)}): ABOUT.MD changelog updated")
        elif args.action == "audience":
            internal = args.audience == "internal"
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_feature_audience(t, args.wbs, internal), True)]
            summary = f"feature {args.wbs} -> {'internal' if internal else 'user-facing'}"
        elif args.action == "decline":
            _check_text("reason", args.reason)
            today = date.today().isoformat()
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_decline_feature(t, args.wbs, args.reason, today), True)]
            summary = f"feature {args.wbs} declined"

            def post(checkout: Path, spec, before: dict[str, str]) -> None:
                notes[:] = [n for n in notes if not n.startswith("release ")]
                about_path = checkout / spec.planning_file("ABOUT.MD")
                about_text = about_path.read_text(encoding="utf-8") if about_path.is_file() else ""
                try:
                    result = releases.decline_in_texts(
                        (checkout / spec.planning_file("PRODUCT.MD")).read_text(encoding="utf-8"), about_text, args.wbs,
                        headline=args.headline)
                except releases.ReleaseError as e:
                    raise CliError(str(e)) from None
                if result is not None:
                    about_path.write_text(result.text, encoding="utf-8")
                    notes.append(f"release {result.version} ({result.tier}; completes {', '.join(result.completes)}): ABOUT.MD changelog updated")
        elif args.action == "reinstate":
            today = date.today().isoformat()
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_reinstate_feature(t, args.wbs, today), True)]
            summary = f"feature {args.wbs} reinstated"
        elif args.action == "score":
            edits = [("PRODUCT.MD", lambda t: product_parser.transform_feature_score(t, args.wbs, args.value, args.effort), True)]
            summary = f"feature {args.wbs} score {args.value}/{args.effort if args.effort is not None else '-'}"
        elif args.action == "add":
            _check_text("feature name", args.name, single_line=True)
            _check_text("feature notes", args.notes)
            req = NewFeature(wbs_prefix=args.prefix, name=args.name, status=_FEATURE_STATUSES[args.status],
                             value=args.value, effort=args.effort, notes=args.notes, owner=args.owner,
                             internal=args.internal)
            summary = f"feature added: {args.name}"

            def add(text: str) -> str:
                nonlocal summary
                new_text, feature = product_parser.transform_add_feature(text, req)
                summary = f"feature {feature.wbs} added: {args.name}"
                return new_text

            edits = [("PRODUCT.MD", add, True)]
        else:  # move
            old, target = args.wbs, args.target_prefix
            summary = f"feature {old} moved"

            def move_product(text: str) -> str:
                nonlocal summary
                new_text, moved = product_parser.transform_move_feature(text, old, target)
                new = moved.wbs
                summary = f"feature {old} moved to {new}"
                state["new"] = new
                left = _mentions(new_text, old)
                notes[:] = [f"{left} other mention(s) of {old} remain in PRODUCT.MD (notes, Known Gaps); review them"] if left else []
                notes.append(f"initiatives in other projects or the manifest that cite {key}:{old} are not updated")
                return new_text

            state: dict[str, str] = {}
            edits = [
                ("PRODUCT.MD", move_product, True),
                ("ABOUT.MD", lambda t: about_parser.transform_rewrite_wbs_refs(t, old, state["new"]), False),
                ("BUGS.MD", lambda t: bugs_parser.transform_rewrite_wbs_refs(t, old, state["new"]), False),
            ]
    else:
        if args.action == "add":
            req = BugCreate(title=args.title, severity=_SEVERITIES[args.severity], notes=args.notes,
                            wbs_ref=args.wbs, owner=args.owner)
            edits = [("BUGS.MD", lambda t: bugs_parser.transform_add_bug(t, req)[0], True)]
            summary = f"bug added: {args.title}"
        elif args.action == "status":
            req = BugUpdate(status=_BUG_STATUSES[args.status], fix_version=args.fix_version, notes=args.notes)
            edits = [("BUGS.MD", lambda t: bugs_parser.transform_update_bug(t, args.id, req)[0], True)]
            summary = f"bug {args.id} -> {req.status.value}"
        else:
            edits = [("BUGS.MD", lambda t: bugs_parser.transform_close_bug(t, args.id, args.resolved_in), True)]
            summary = f"bug {args.id} closed"

    result = _apply(reg, key, edits, msg or label, actor, chart, post)
    where = f"{result.branch} @ {result.sha[:7]}" if result.changed else "no change"
    return "\n".join([f"{key}: {summary} ({where})", *[f"  note: {n}" for n in notes]])


def _run_structure(reg: Registry, key: str, actor: Actor, args: argparse.Namespace) -> str:
    from . import structure_check
    spec = reg.get(key).spec
    if args.action in ("show", "check"):
        reg.refresh(key)
        doc = product_parser.parse(reg.get(key).path / spec.planning_file("PRODUCT.MD"))
        if args.action == "show":
            return "\n".join(f"{a.number}. {a.title}\n" + "\n".join(
                f"   {sa.wbs_prefix} {sa.title} ({len(sa.features)} feature{'' if len(sa.features) == 1 else 's'})" for sa in a.sub_areas)
                for a in doc.wbs_areas)
        found = structure_check.check(doc)
        if found:
            raise CliError(f"{key}: Product Scope and the WBS have drifted ({len(found)}):\n  - " + "\n  - ".join(found))
        return f"{key}: Product Scope lines up with the WBS"
    if args.action == "move" or (args.action in ("sub", "area") and args.verb in ("merge", "move")):
        return _run_wbs_move(reg, key, actor, args)
    notes: list[str] = []
    edits: list[Edit]
    if args.action == "renumber":
        old, new = args.old, args.new
        changed: list[str] = []

        def renumber(text: str) -> str:
            new_text, codes = product_parser.transform_renumber_sub_area(text, old, new)
            changed[:] = codes
            return new_text

        def refs(rewrite):
            def fn(text: str) -> str:
                for code in changed:
                    text = rewrite(text, code, new + code[len(old):])
                return text
            return fn

        edits = [("PRODUCT.MD", renumber, True), ("ABOUT.MD", refs(about_parser.transform_rewrite_wbs_refs), False),
                 ("BUGS.MD", refs(bugs_parser.transform_rewrite_wbs_refs), False)]
        summary = f"sub-area {old} renumbered to {new}"
        notes.append(f"initiatives in other projects or the manifest that cite {key}:{old}.N are not updated; "
                     "free-text mentions in notes and Known Gaps are left as they are")
    else:
        verb = args.verb

        def restructure(text: str) -> str:
            areas = product_parser.structure_of(text)
            if args.action == "area":
                if verb == "add":
                    areas.append({"number": None, "title": args.title, "sub_areas": []})
                else:
                    hit = next((a for a in areas if a["number"] == args.number), None)
                    if hit is None:
                        raise CliError(f"no area {args.number}")
                    if verb == "rename":
                        hit["title"] = args.title
                    else:
                        areas.remove(hit)       # refused below while any of its sub-areas holds features
            else:
                if verb == "add":
                    hit = next((a for a in areas if a["number"] == args.area), None)
                    if hit is None:
                        raise CliError(f"no area {args.area}")
                    hit["sub_areas"].append({"prefix": None, "title": args.title})
                else:
                    owner = next((a for a in areas if any(x["prefix"] == args.prefix for x in a["sub_areas"])), None)
                    if owner is None:
                        raise CliError(f"no sub-area {args.prefix}")
                    sub = next(x for x in owner["sub_areas"] if x["prefix"] == args.prefix)
                    if verb == "rename":
                        sub["title"] = args.title
                    else:
                        owner["sub_areas"].remove(sub)
            return product_parser.transform_structure(text, areas)

        edits = [("PRODUCT.MD", restructure, True)]
        summary = f"WBS structure: {args.action} {verb}"
    result = _apply(reg, key, edits, args.message or (lambda: summary), actor, args.chart)
    where = f"{result.branch} @ {result.sha[:7]}" if result.changed else "no change"
    return "\n".join([f"{key}: {summary} ({where})", *[f"  note: {n}" for n in notes]])


def _run_wbs_move(reg: Registry, key: str, actor: Actor, args: argparse.Namespace) -> str:
    """`structure sub merge`, `structure area merge`, `structure move`: one commit across PRODUCT, ABOUT and BUGS."""
    from . import wbs_merge
    spec = reg.get(key).spec
    names = ("PRODUCT.MD", "ABOUT.MD", "BUGS.MD")

    def compute(texts: list[str]) -> "wbs_merge.MoveResult":
        try:
            if args.action == "move":
                return wbs_merge.move_features(*texts, args.wbs, args.into)
            if args.action == "sub" and args.verb == "move":
                return wbs_merge.move_sub_area(*texts, args.prefix, args.to_area)
            if args.action == "area":
                return wbs_merge.merge_area(*texts, args.number, args.into, fold_scope=args.fold_scope)
            return wbs_merge.merge_sub_area(*texts, args.prefix, args.into, fold_scope=args.fold_scope)
        except ValueError as exc:
            raise CliError(f"{key}: {exc}") from exc

    def describe(r: "wbs_merge.MoveResult") -> str:
        lines = [f"{old} -> {new}" for old, new in r.mapping.items()] or ["no features to move"]
        if r.new_sub_area:
            lines.insert(0, f"{args.prefix} is now {r.new_sub_area}")
        if r.removed_sub_area:
            lines.append(f"{r.removed_sub_area} removed")
        if r.scope_item != "none":
            lines.append(f"Product Scope item {r.scope_item}")
        lines.append(f"{r.initiatives_updated} initiative reference(s) and {r.bugs_updated} bug(s) rewritten")
        return "\n".join(f"  {x}" for x in lines)

    if args.dry_run:
        reg.refresh(key)
        root = reg.get(key).path
        texts = [(p.read_text(encoding="utf-8") if (p := root / spec.planning_file(n)).is_file() else "") for n in names]
        r = compute(texts)
        return "\n".join([f"{key}: dry run, nothing written", describe(r), *[f"  note: {n}" for n in r.notes]])

    done: dict[str, "wbs_merge.MoveResult"] = {}

    def fn(checkout: Path) -> None:
        paths = [checkout / spec.planning_file(n) for n in names]
        if not paths[0].is_file():
            raise CliError(f"{key}: {spec.planning_file(names[0])} does not exist")
        texts = [p.read_text(encoding="utf-8") if p.is_file() else "" for p in paths]
        r = compute(texts)
        for p, old, new in zip(paths, texts, (r.product, r.about, r.bugs)):
            if p.is_file() and new != old:
                p.write_text(new, encoding="utf-8")
        if args.chart:
            _run_chart(checkout / spec.planning_dir)
        done["r"] = r

    what = (f"features {', '.join(args.wbs)}" if args.action == "move"
            else f"area {args.number}" if args.action == "area" else f"sub-area {args.prefix}")
    dest = f"area {args.to_area}" if getattr(args, "verb", None) == "move" else args.into
    result = edit(reg, key, fn, args.message or f"WBS: {what} moved into {dest}", actor)
    r = done["r"]
    where = f"{result.branch} @ {result.sha[:7]}" if result.changed else "no change"
    return "\n".join([f"{key}: {what} moved into {dest} ({where})", describe(r), *[f"  note: {n}" for n in r.notes]])


def _run_complete(reg: Registry, key: str, actor: Actor, args: argparse.Namespace) -> str:
    """`initiative complete`: today's changelog entry records the initiative, with no feature bullet."""
    made: list[releases.ReleaseResult] = []

    def post(checkout: Path, spec, before: dict[str, str]) -> None:
        made.clear()
        about_path = checkout / spec.planning_file("ABOUT.MD")
        product = product_parser._parse_text((checkout / spec.planning_file("PRODUCT.MD")).read_text(encoding="utf-8"))
        try:
            result = releases.record_completion(about_path.read_text(encoding="utf-8"), product, [args.name], headline=args.headline)
        except releases.ReleaseError as e:
            raise CliError(f"{key}: {e}") from None
        about_path.write_text(result.text, encoding="utf-8")
        made.append(result)

    edits = [("ABOUT.MD", lambda t: t, True), ("PRODUCT.MD", lambda t: t, True)]
    res = _apply(reg, key, edits, args.message or f"initiative {args.name} complete", actor, False, post)
    r = made[0]
    where = f"{res.branch} @ {res.sha[:7]}" if res.changed else "no change"
    return f"{key}: initiative {', '.join(r.completes)} complete ({where})\n  note: release {r.version} ({r.tier}): ABOUT.MD changelog updated"


def _run_inbox(reg: Registry, key: str, actor: Actor, args: argparse.Namespace) -> str:
    spec = reg.get(key).spec
    out: list[str] = []

    def change(fn: Callable[[Path], None], message: str) -> str:
        res = edit(reg, key, lambda checkout: fn(checkout / spec.planning_dir), message, actor)
        return f"{key}: {message} ({res.branch} @ {res.sha[:7]})" if res.changed else f"{key}: no change"

    if args.action == "list":
        reg.refresh(key)
        items = _inbox.list_items(reg.get(key).planning_root, include_archive=args.all)
        if not items:
            return f"{key}: inbox is empty"
        return "\n".join(f"{i.id}  {i.kind:<7} {'STALE ' if i.stale else ''}{'ARCHIVED ' if i.archived else ''}"
                         f"{i.title}  ({i.submitter}, {i.age_days}d)" for i in items)
    try:
        if args.action == "submit":
            who = args.submitter or actor.name
            made: dict[str, str] = {}

            def add(root: Path) -> None:
                made["id"] = _inbox.write_item(root, args.type, args.title, args.body, who,
                                               args.severity or "", args.wbs or "").id
            line = change(add, f"inbox: {args.type} submitted: {args.title}")
            return f"{line}\n  id: {made.get('id', '?')}"
        if args.action == "promote":
            made = {}

            def pro(root: Path) -> None:
                made["what"] = _inbox.promote(root, args.id, args.prefix or "", args.value)
            line = change(pro, f"inbox: promote {args.id}")
            return f"{line}\n  became: {made.get('what')}"
        if args.action == "decline":
            return change(lambda root: _inbox.decline(root, args.id, reason=args.reason or ""), f"inbox: decline {args.id}: {args.reason}")
        if args.action == "duplicate":
            return change(lambda root: _inbox.decline(root, args.id, duplicate_of=args.of or ""), f"inbox: duplicate {args.id} of {args.of}")
        if args.action == "breakout":
            feats = [_parse_feature(f) for f in args.feature]
            made = {}

            def bo(root: Path) -> None:
                made["what"] = _inbox.breakout(root, args.id, feats, args.link)
                made.pop("note", None)
                if args.link and (root / "ABOUT.MD").is_file():   # linking only finished features can leave the initiative complete
                    about_text = (root / "ABOUT.MD").read_text(encoding="utf-8")
                    names = [i.name for i in about_parser._parse_text(about_text).initiatives if set(args.link) & set(i.items)]
                    note = releases.completion_note(about_text, (root / "PRODUCT.MD").read_text(encoding="utf-8"), names)
                    if note:
                        made["note"] = f"initiative {note}"
            line = change(bo, f"inbox: {args.id} broken out into features")
            return "\n".join([line, f"  became: {made.get('what')}", *([f"  note: {made['note']}"] if made.get("note") else [])])
        moved: list[str] = []
        line = change(lambda root: moved.extend(_inbox.sweep(root)), "inbox: archive stale items")
        return f"{line}\n  archived: {len(moved)}"
    except _inbox.InboxError as exc:
        raise CliError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    try:
        print(run(build_parser().parse_args(argv)))
        return 0
    except (CliError, ManifestError, RegistryError, ValueError) as exc:
        print(f"strategy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
