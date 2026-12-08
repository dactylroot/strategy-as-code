from __future__ import annotations
import io
import re
import zipfile
from datetime import date
import tempfile
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import HTMLResponse, StreamingResponse, Response
from watchfiles import awatch
from pydantic import BaseModel

from ..config import settings
from ..manifest import normalize_name
from .. import hub_identity
from .. import releases
from .. import session_store
from ..models import (
    FeatureUpdate, NewFeature, RoadmapUpdate, RoadmapFeaturesUpdate,
    BugCreate, BugUpdate, FeatureStatus,
)
from ..parsers import product as product_parser
from ..parsers import about as about_parser
from ..parsers import bugs as bugs_parser
from .. import wbs as wbs_module
from .. import wbs_merge
from .. import git_sync
from ..program_write import program_write, refuse_when_scoped, request_email
from ..template_env import templates

router = APIRouter(dependencies=[Depends(hub_identity.refuse_cross_site_writes)])


@router.get("/sync-status")
def get_sync_status():
    """Content git-sync health. `healthy: false` means edits are being written
    to disk but are NOT reaching the content-sync branch - so they will be lost
    on the next container recreation (see git_sync.py / redeploy workflow)."""
    return git_sync.get_status()

_EMPTY_BUGS = bugs_parser._EMPTY_BUGS


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _session(request: Request) -> session_store.Session | None:
    return session_store.get(request.headers.get("X-Session-ID"))


def _default_owner(request: Request, owner: str | None) -> str | None:
    """Fall back to the host app's identity for the user who's actually
    making the request, forwarded via X-Host-User (see the Embedded
    deployment mode in README.md) - only used when the caller didn't set
    owner explicitly."""
    return owner or request_email(request) or None


def _require_session(request: Request) -> session_store.Session:
    s = _session(request)
    if s is None:
        raise HTTPException(status_code=401, detail="session_expired")
    return s


# ── Product / Features ───────────────────────────────────────────────────────

@router.get("/product")
def get_product(request: Request):
    s = _session(request)
    if s:
        return product_parser._parse_text(s.get_file("PRODUCT.MD"))
    return product_parser.parse(settings.product_md)


@router.patch("/features/{wbs:path}")
@program_write("feature {wbs} updated")
def patch_feature(wbs: str, body: FeatureUpdate, request: Request):
    s = _session(request)
    if body.name is not None and (
        not body.name.strip() or "|" in body.name or len(body.name.splitlines()) > 1
    ):
        raise HTTPException(status_code=400, detail="Feature name cannot be empty, contain '|', or span multiple lines")
    score_explicit = 'value' in body.model_fields_set or 'effort' in body.model_fields_set

    def _apply(text: str) -> str:
        if body.name is not None:
            text = product_parser.transform_feature_name(text, wbs, body.name)
        if body.status is not None:
            text = product_parser.transform_feature_status(text, wbs, body.status)
            # A gap flag means "this needs attention" - once a feature actually
            # ships (Live) or is fully accepted (Released), that concern is
            # resolved, so clear it automatically unless this same request is
            # also explicitly setting the flag (e.g. flagging it again on the
            # way to Released for a follow-up concern).
            if body.status in (FeatureStatus.live, FeatureStatus.released) and 'flagged' not in body.model_fields_set:
                text = product_parser.transform_feature_flagged(text, wbs, False)
        if score_explicit:
            text = product_parser.transform_feature_score(text, wbs, body.value, body.effort)
        if body.notes is not None:
            text = product_parser.transform_feature_notes(text, wbs, body.notes)
        if body.flagged is not None:
            text = product_parser.transform_feature_flagged(text, wbs, body.flagged)
        if body.owner is not None:
            text = product_parser.transform_feature_owner(text, wbs, body.owner)
        if body.uat_confirmed is not None:
            text = product_parser.transform_feature_uat(text, wbs, body.uat_confirmed)
        if body.internal is not None:
            text = product_parser.transform_feature_audience(text, wbs, body.internal)
        return text

    releasing = body.status == FeatureStatus.released and not body.no_changelog

    def _release(before: str, after: str, about: str):
        """The ABOUT.MD with this release recorded (None: nothing to record). Raises before anything is written."""
        try:
            return releases.release_in_texts(before, after, about, wbs, summary=body.release_summary,
                                             headline=body.release_headline, tier=body.release_tier)
        except releases.ReleaseError as e:
            raise HTTPException(status_code=422, detail=str(e))

    try:
        if s:
            before = s.get_file("PRODUCT.MD")
            text = _apply(before)
            released = _release(before, text, s.get_file("ABOUT.MD")) if releasing else None
            s.set_file("PRODUCT.MD", text)
            updated = {"product_md": text}
            if released:
                s.set_file("ABOUT.MD", released.text)
                updated["about_md"] = released.text
        else:
            lock = product_parser._lock_for(settings.product_md)
            with lock:
                before = settings.product_md.read_text(encoding="utf-8")
                text = _apply(before)
                released = None
                if releasing:
                    about_path = settings.about_md
                    released = _release(before, text, about_path.read_text(encoding="utf-8") if about_path.is_file() else "")
                product_parser._atomic_write(settings.product_md, text)
                if released:
                    product_parser._atomic_write(settings.about_md, released.text)
            updated = {}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    if _is_htmx(request):
        text_src = s.get_file("PRODUCT.MD") if s else settings.product_md.read_text(encoding="utf-8")
        product = product_parser._parse_text(text_src)
        feature = next(
            (f for area in product.wbs_areas for sa in area.sub_areas for f in sa.features if f.wbs == wbs),
            None,
        )
        if feature is None:
            raise HTTPException(status_code=404, detail=f"Feature {wbs} not found after update")
        return templates.TemplateResponse(request, "partials/feature_row.html", {"feature": feature})
    return {"ok": True, **updated}


class MoveFeatureBody(BaseModel):
    target_prefix: str


@router.post("/features/{wbs:path}/move")
@program_write("feature {wbs} moved")
def move_feature(wbs: str, body: MoveFeatureBody, request: Request):
    s = _session(request)
    try:
        if s:
            product_text = s.get_file("PRODUCT.MD")
            product_text, new_feature = product_parser.transform_move_feature(product_text, wbs, body.target_prefix)
            s.set_file("PRODUCT.MD", product_text)
            return {"ok": True, "new_wbs": new_feature.wbs, "updated": {"product_md": product_text}}
        else:
            new_feature = product_parser.move_feature(settings.product_md, wbs, body.target_prefix)
            return {"ok": True, "new_wbs": new_feature.wbs}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class DeclineFeatureBody(BaseModel):
    reason: str
    headline: str | None = None     # what changed for users, when the decline completes an initiative


def _edit_product(request: Request, fn):
    """Apply `fn(text) -> text` to PRODUCT.MD (the session's copy or the file); a ValueError is a 400 or 404."""
    s = _session(request)
    try:
        if s:
            text = fn(s.get_file("PRODUCT.MD"))
            s.set_file("PRODUCT.MD", text)
            return {"ok": True, "product_md": text}
        lock = product_parser._lock_for(settings.product_md)
        with lock:
            text = fn(settings.product_md.read_text(encoding="utf-8"))
            product_parser._atomic_write(settings.product_md, text)
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=404 if "not found" in str(e) else 400, detail=str(e))


@router.post("/features/{wbs:path}/decline")
@program_write("feature {wbs} declined")
def decline_feature(wbs: str, body: DeclineFeatureBody, request: Request):
    """Decline `wbs`; when that leaves an initiative with every remaining feature done, its release is recorded in ABOUT.MD too."""
    today = date.today().isoformat()
    s = _session(request)

    def _completion(after: str, about: str):
        try:
            return releases.decline_in_texts(after, about, wbs, headline=body.headline)
        except releases.ReleaseError as e:
            raise HTTPException(status_code=422, detail=str(e))

    try:
        if s:
            text = product_parser.transform_decline_feature(s.get_file("PRODUCT.MD"), wbs, body.reason, today)
            released = _completion(text, s.get_file("ABOUT.MD"))
            s.set_file("PRODUCT.MD", text)
            updated = {"product_md": text}
            if released:
                s.set_file("ABOUT.MD", released.text)
                updated["about_md"] = released.text
            return {"ok": True, **updated}
        lock = product_parser._lock_for(settings.product_md)
        with lock:
            text = product_parser.transform_decline_feature(settings.product_md.read_text(encoding="utf-8"), wbs, body.reason, today)
            about_path = settings.about_md
            released = _completion(text, about_path.read_text(encoding="utf-8") if about_path.is_file() else "")
            product_parser._atomic_write(settings.product_md, text)
            if released:
                product_parser._atomic_write(settings.about_md, released.text)
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=404 if "not found" in str(e) else 400, detail=str(e))


@router.post("/features/{wbs:path}/reinstate")
@program_write("feature {wbs} reinstated")
def reinstate_feature(wbs: str, request: Request):
    today = date.today().isoformat()
    return _edit_product(request, lambda t: product_parser.transform_reinstate_feature(t, wbs, today))


@router.post("/features")
@program_write("feature added")
def post_feature(body: NewFeature, request: Request):
    s = _session(request)
    if "|" in body.name or len(body.name.splitlines()) > 1:
        raise HTTPException(status_code=400, detail="Feature name cannot contain '|' or span multiple lines")
    if "|" in body.notes:
        raise HTTPException(status_code=400, detail="Feature notes cannot contain '|'")
    body = body.model_copy(update={"owner": _default_owner(request, body.owner)})
    try:
        if s:
            text = s.get_file("PRODUCT.MD")
            text, feature = product_parser.transform_add_feature(text, body)
            s.set_file("PRODUCT.MD", text)
        else:
            feature = product_parser.add_feature(settings.product_md, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if _is_htmx(request):
        return templates.TemplateResponse(request, "partials/feature_row.html", {"feature": feature})
    return feature


# ── Roadmap ───────────────────────────────────────────────────────────────────

@router.get("/about")
def get_about(request: Request):
    s = _session(request)
    if s:
        return about_parser._parse_text(s.get_file("ABOUT.MD"))
    return about_parser.parse(settings.about_md)


@router.get("/about/html")
def get_about_html(request: Request):
    """The project's ABOUT.MD rendered, with its newest released version, for the About page its app shows."""
    import markdown as md
    s = _session(request)
    text = s.get_file("ABOUT.MD") or "" if s else (
        settings.about_md.read_text(encoding="utf-8") if settings.about_md.exists() else "")
    released = [e.version for e in about_parser._parse_text(text).changelog if not e.in_progress]
    return {"content_html": md.markdown(text, extensions=["tables", "fenced_code", "nl2br"]),
            "version": released[0] if released else ""}


@router.put("/roadmap")
@program_write("backlog updated")
def put_roadmap(body: RoadmapUpdate, request: Request):
    s = _session(request)
    if s:
        text = s.get_file("ABOUT.MD")
        s.set_file("ABOUT.MD", about_parser.transform_update_roadmap(text, body))
    else:
        about_parser.update_roadmap(settings.about_md, body)
    return {"ok": True}


@router.put("/roadmap/features")
@program_write("initiatives and backlog updated")
def put_roadmap_features(body: RoadmapFeaturesUpdate, request: Request):
    s = _session(request)
    if s:
        about_text = s.get_file("ABOUT.MD")
        about_text = about_parser.transform_update_initiatives(about_text, body.initiatives)
        about_text = about_parser.transform_update_roadmap(about_text, RoadmapUpdate(backlog=body.freeform_backlog))
        s.set_file("ABOUT.MD", about_text)
    else:
        lock = about_parser._lock_for(settings.about_md)
        with lock:
            text = settings.about_md.read_text(encoding="utf-8")
            text = about_parser.transform_update_initiatives(text, body.initiatives)
            text = about_parser.transform_update_roadmap(text, RoadmapUpdate(backlog=body.freeform_backlog))
            about_parser._atomic_write(settings.about_md, text)
    return {"ok": True}


# ── WBS Chart ─────────────────────────────────────────────────────────────────

@router.post("/wbs/regenerate")
@program_write("WBS chart regenerated")
def regenerate_wbs(request: Request):
    s = _session(request)
    if s:
        # Write session files to a temp dir, run the script, clean up
        import tempfile as _tmp, shutil
        tmp_dir = Path(_tmp.mkdtemp(prefix="pac_wbs_"))
        try:
            for fname, content in s.files.items():
                (tmp_dir / fname).write_text(content, encoding="utf-8")
            result = wbs_module.regenerate(tmp_dir)
        except (FileNotFoundError, RuntimeError) as e:
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return result
    else:
        try:
            result = wbs_module.regenerate(settings.project_dir)
        except (FileNotFoundError, RuntimeError) as e:
            raise HTTPException(status_code=500, detail=str(e))
        return result


# ── Project switching (disk-mode only) ───────────────────────────────────────

class SwitchProjectBody(BaseModel):
    project_dir: str

@router.get("/browse")
def browse_directory(path: str = ""):
    import os
    target = Path(path).expanduser().resolve() if path else Path.home()
    try:
        dirs = []
        for entry in sorted(target.iterdir(), key=lambda e: e.name.lower()):
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            try:
                entry.stat()
            except PermissionError:
                continue
            dirs.append({
                "name": entry.name,
                "path": str(entry),
                "is_project": (entry / "PRODUCT.MD").exists(),
            })
        parent = str(target.parent) if target != target.parent else None
        return {"path": str(target), "parent": parent, "dirs": dirs}
    except PermissionError:
        raise HTTPException(status_code=403, detail="Permission denied")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Path not found")


@router.post("/switch-project", dependencies=[Depends(refuse_when_scoped("Switching projects"))])
def switch_project_api(body: SwitchProjectBody):
    if settings.lock_project:
        raise HTTPException(status_code=403, detail="Project switching is disabled on this instance.")
    from ..config import switch_project as _switch
    try:
        _switch(Path(body.project_dir))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "project_dir": str(settings.project_dir), "title": settings.app_title}


@router.get("/project/download")
def download_project(request: Request):
    s = _session(request)
    if s:
        candidates = {k: v for k, v in s.files.items() if k.endswith(".MD")}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in candidates.items():
                zf.writestr(name, content)
        buf.seek(0)
        safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in s.title)
        filename = f"{safe_title or 'project'}_project.zip"
    else:
        candidates = {
            "PRODUCT.MD": settings.product_md,
            "ABOUT.MD":   settings.about_md,
            "README.MD":  settings.readme_md,
            "BUGS.MD":    settings.bugs_md,
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, path in candidates.items():
                if path.exists():
                    zf.write(path, name)
        buf.seek(0)
        safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in settings.app_title)
        filename = f"{safe_title}_project.zip"

    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/project/upload")
async def upload_project(files: list[UploadFile] = File(...)):
    for f in files:
        if not (f.filename or "").lower().endswith(".md"):
            raise HTTPException(status_code=400, detail=f"Only .md files are accepted, got: {f.filename}")

    file_contents: dict[str, str] = {}
    for f in files:
        content = await f.read()
        filename = Path(f.filename).name.upper()
        file_contents[filename] = content.decode("utf-8")

    if "PRODUCT.MD" not in file_contents:
        raise HTTPException(status_code=400, detail="PRODUCT.MD is required.")

    text = file_contents["PRODUCT.MD"]
    m = re.match(r"^# (.+)", text)
    raw = m.group(1).strip() if m else "Project"
    title = re.sub(r"\s*[-–—]\s*(Product\s+)?Overview\s*$", "", raw, flags=re.IGNORECASE).strip()

    sid = session_store.create(file_contents, title=title)
    return {"ok": True, "title": title, "session_id": sid}


# ── Markdown preview ─────────────────────────────────────────────────────────

class MarkdownPreviewBody(BaseModel):
    content: str


@router.post("/markdown/preview")
def markdown_preview(body: MarkdownPreviewBody):
    import markdown as md
    html = md.markdown(body.content, extensions=["tables", "fenced_code"])
    return {"html": html}


# ── Product structure editing ─────────────────────────────────────────────────

class SectionUpdate(BaseModel):
    content: str


@router.put("/structure/users")
@program_write("users section updated")
def put_users(body: SectionUpdate, request: Request):
    s = _session(request)
    try:
        if s:
            s.set_file("PRODUCT.MD", product_parser.transform_users(s.get_file("PRODUCT.MD"), body.content))
        else:
            product_parser.update_users(settings.product_md, body.content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@router.put("/structure/workflows")
@program_write("workflows section updated")
def put_workflows(body: SectionUpdate, request: Request):
    s = _session(request)
    try:
        if s:
            s.set_file("PRODUCT.MD", product_parser.transform_workflows(s.get_file("PRODUCT.MD"), body.content))
        else:
            product_parser.update_workflows(settings.product_md, body.content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


class StructureSubArea(BaseModel):
    prefix: str | None = None
    title: str


class StructureArea(BaseModel):
    number: int | None = None
    title: str
    sub_areas: list[StructureSubArea] = []


class StructureUpdate(BaseModel):
    areas: list[StructureArea]


@router.put("/structure/wbs")
@program_write("WBS structure updated")
def put_wbs_structure(body: StructureUpdate, request: Request):
    """Define the first two WBS levels: areas and sub-areas, in order. Existing ones carry their code;
    new ones are given the next free code. Features are never touched."""
    s = _session(request)
    areas = [a.model_dump() for a in body.areas]
    try:
        if s:
            s.set_file("PRODUCT.MD", product_parser.transform_structure(s.get_file("PRODUCT.MD"), areas))
        else:
            product_parser.update_structure(settings.product_md, areas)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


class WbsMoveBody(BaseModel):
    """Merge sub-area `source` into `target`, or (with `wbs`) move just those features to `target`.
    `area` retires a whole area into `target` instead; `source` with `to_area` moves the sub-area under that area."""
    target: str = ""
    source: str | None = None
    area: int | None = None
    to_area: int | None = None      # with `source`: move the sub-area itself under this area
    wbs: list[str] = []
    fold_scope: bool = False


def _wbs_move(body: WbsMoveBody, product: str, about: str, bugs: str) -> wbs_merge.MoveResult:
    try:
        if body.wbs:
            return wbs_merge.move_features(product, about, bugs, body.wbs, body.target)
        if body.area is not None:
            return wbs_merge.merge_area(product, about, bugs, body.area, body.target, fold_scope=body.fold_scope)
        if body.source and body.to_area is not None:
            return wbs_merge.move_sub_area(product, about, bugs, body.source, body.to_area)
        if body.source:
            return wbs_merge.merge_sub_area(product, about, bugs, body.source, body.target, fold_scope=body.fold_scope)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    raise HTTPException(status_code=400, detail="Say what to move: `source`, `area` or `wbs`.")


def _read_optional(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


@router.post("/structure/wbs/preview")
def preview_wbs_move(body: WbsMoveBody, request: Request):
    """What a merge or move would do (new codes, references rewritten, scope item), writing nothing."""
    s = _session(request)
    if s:
        files = (s.get_file("PRODUCT.MD"), s.get_file("ABOUT.MD"), s.get_file("BUGS.MD"))
    else:
        files = (settings.product_md.read_text(encoding="utf-8"), _read_optional(settings.about_md),
                 _read_optional(settings.bugs_md))
    return _wbs_move(body, *files).report()


@router.post("/structure/wbs/move")
@program_write("WBS restructured: features moved")
def move_wbs(body: WbsMoveBody, request: Request):
    """Merge a sub-area (or area) into another sub-area, or move chosen features there. The features get
    new codes in the target, and initiatives and bugs that cite them follow."""
    s = _session(request)
    if s:
        result = _wbs_move(body, s.get_file("PRODUCT.MD"), s.get_file("ABOUT.MD"), s.get_file("BUGS.MD"))
        s.set_file("PRODUCT.MD", result.product)
        if result.about:
            s.set_file("ABOUT.MD", result.about)
        if result.bugs:
            s.set_file("BUGS.MD", result.bugs)
        return {"ok": True, **result.report(), "updated": {"product_md": result.product}}
    paths = [settings.product_md, settings.about_md, settings.bugs_md]
    locks = [product_parser._lock_for(pth) for pth in paths]
    with locks[0], locks[1], locks[2]:
        result = _wbs_move(body, *(_read_optional(pth) for pth in paths))
        for pth, new in zip(paths, (result.product, result.about, result.bugs)):
            if pth.exists() and new != pth.read_text(encoding="utf-8"):
                product_parser._atomic_write(pth, new)
    return {"ok": True, **result.report()}


@router.put("/structure/scope")
@program_write("scope section updated")
def put_scope(body: SectionUpdate, request: Request):
    s = _session(request)
    try:
        if s:
            s.set_file("PRODUCT.MD", product_parser.transform_scope(s.get_file("PRODUCT.MD"), body.content))
        else:
            product_parser.update_scope(settings.product_md, body.content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


# ── Bug screenshots ───────────────────────────────────────────────────────────

# Session-mode screenshots (in-memory, keyed by session_id → bug_id)
_session_screenshots: dict[str, dict[int, tuple[bytes, str]]] = {}

_SCREENSHOT_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp",
}


def _screenshots_dir() -> Path:
    d = settings.project_dir / ".screenshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/bugs/{bug_id}/screenshot")
@program_write("bug {bug_id} screenshot attached")
def upload_bug_screenshot(bug_id: int, request: Request, file: UploadFile = File(...)):
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="Only image files are accepted")
    data = file.file.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Screenshot must be under 10 MB")
    content_type = file.content_type or "image/png"
    ext = Path(file.filename or "screenshot.png").suffix.lower() or ".png"
    s = _session(request)
    if s:
        _session_screenshots.setdefault(s.session_id, {})[bug_id] = (data, content_type)
    else:
        # A program project's screenshot is committed with the write, so it goes where no project ignores it.
        d = settings.project_dir / inbox_lib.SCREENSHOTS if _scope.scope_key() else _screenshots_dir()
        d.mkdir(parents=True, exist_ok=True)
        for folder in (inbox_lib.SCREENSHOTS, inbox_lib.LEGACY_SCREENSHOTS):
            for old in (settings.project_dir / folder).glob(f"bug_{bug_id}.*"):
                old.unlink(missing_ok=True)
        (d / f"bug_{bug_id}{ext}").write_bytes(data)
    return {"ok": True}


@router.get("/bugs/{bug_id}/screenshot")
def get_bug_screenshot(bug_id: int, request: Request, sid: str | None = None):
    # img tags can't send custom headers, so session_id is also accepted as a query param
    s = _session(request) or (session_store.get(sid) if sid else None)
    if s:
        entry = _session_screenshots.get(s.session_id, {}).get(bug_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="No screenshot")
        data, content_type = entry
        return Response(content=data, media_type=content_type)
    path = inbox_lib.find_bug_screenshot(settings.project_dir, bug_id)
    if path is None:
        raise HTTPException(status_code=404, detail="No screenshot")
    return Response(
        content=path.read_bytes(),
        media_type=_SCREENSHOT_MIME.get(path.suffix.lower(), "image/png"),
    )


# ── Bug tracking ─────────────────────────────────────────────────────────────

@router.get("/bugs")
def get_bugs(request: Request):
    s = _session(request)
    if s:
        return bugs_parser._parse_text(s.get_file("BUGS.MD") or _EMPTY_BUGS)
    return bugs_parser.parse(settings.bugs_md)


@router.post("/bugs")
@program_write("bug added")
def post_bug(body: BugCreate, request: Request):
    body = body.model_copy(update={"owner": _default_owner(request, body.owner)})
    s = _session(request)
    if s:
        text = s.get_file("BUGS.MD") or _EMPTY_BUGS
        text, bug = bugs_parser.transform_add_bug(text, body)
        s.set_file("BUGS.MD", text)
        return bug
    return bugs_parser.add_bug(settings.bugs_md, body)


@router.patch("/bugs/{bug_id}")
@program_write("bug {bug_id} updated")
def patch_bug(bug_id: int, body: BugUpdate, request: Request):
    s = _session(request)
    try:
        if s:
            text = s.get_file("BUGS.MD") or _EMPTY_BUGS
            text, bug = bugs_parser.transform_update_bug(text, bug_id, body)
            s.set_file("BUGS.MD", text)
            return bug
        return bugs_parser.update_bug(settings.bugs_md, bug_id, body)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/bugs/{bug_id}/close")
@program_write("bug {bug_id} closed")
def close_bug(bug_id: int, request: Request, body: dict = {}):
    resolved_in = body.get("resolved_in", "") if isinstance(body, dict) else ""
    s = _session(request)
    try:
        if s:
            text = s.get_file("BUGS.MD") or _EMPTY_BUGS
            s.set_file("BUGS.MD", bugs_parser.transform_close_bug(text, bug_id, resolved_in))
        else:
            bugs_parser.close_bug(settings.bugs_md, bug_id, resolved_in)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    # Delete screenshot now that the bug is closed
    if s:
        _session_screenshots.get(s.session_id, {}).pop(bug_id, None)
    else:
        for folder in (inbox_lib.SCREENSHOTS, inbox_lib.LEGACY_SCREENSHOTS):
            for old in (settings.project_dir / folder).glob(f"bug_{bug_id}.*"):
                old.unlink(missing_ok=True)
    return {"ok": True}


# ── Live reload (SSE) ────────────────────────────────────────────────────────

_EVENTS_IDLE_MS = 5000


@router.get("/events")
async def events(request: Request):
    s = _session(request)

    async def stream():
        if s:
            return  # session files are in-memory; nothing to watch
        watch_paths = [
            str(p) for p in [
                settings.product_md,
                settings.about_md,
                settings.readme_md,
                settings.bugs_md,
            ] if p.exists()
        ]
        if not watch_paths:
            return
        # Wake every few seconds even when nothing changed, so a client that went away ends its watcher
        # then rather than at the next file change.
        async for changes in awatch(*watch_paths, rust_timeout=_EVENTS_IDLE_MS, yield_on_timeout=True):
            if await request.is_disconnected():
                return
            if changes:
                yield "data: changed\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



# ── Inbox (program mode only: submissions are files committed to the project repo) ──

from collections import defaultdict, deque   # noqa: E402
import time as _time                          # noqa: E402
from .. import inbox as inbox_lib             # noqa: E402
from .. import scope as _scope                # noqa: E402
from ..program_write import request_actor, request_email  # noqa: E402
from .. import hub_identity as _hub          # noqa: E402

_SUBMIT_LIMIT = 10          # submissions per submitter per project per hour
_submit_log: dict[tuple[str, str], deque] = defaultdict(deque)


def _require_program() -> None:
    if not _scope.scope_key():
        raise HTTPException(status_code=404, detail="The inbox is only available for program projects.")


def _rate_limit(request: Request) -> None:
    """Dependency, so a retried write attempt is not counted twice."""
    _require_program()
    actor = request_actor(request)
    log, now = _submit_log[(_scope.scope_key(), actor.name if actor else "anonymous")], _time.time()
    while log and now - log[0] > 3600:
        log.popleft()
    if len(log) >= _SUBMIT_LIMIT:
        raise HTTPException(status_code=429, detail="Too many submissions; try again later.")
    log.append(now)


class InboxSubmit(BaseModel):
    type: str
    title: str
    body: str = ""
    severity: str = ""
    wbs: str = ""


class InboxEdit(BaseModel):
    title: str | None = None
    body: str | None = None
    severity: str | None = None
    wbs: str | None = None


class InboxPromote(BaseModel):
    prefix: str = ""
    value: int | None = None


class InboxDecline(BaseModel):
    reason: str = ""
    duplicate_of: str = ""


@router.get("/inbox")
def list_inbox(request: Request):
    _require_program()
    return [i.__dict__ for i in inbox_lib.list_items(settings.project_dir)]


@router.get("/limited/features")
def limited_features(request: Request):
    """The Features page as data, for an app that shows it to a person itself (see planning_token): every feature, and
    the person's own submissions. The same rows the contributor page lists."""
    product = product_parser.parse(settings.product_md)
    features = sorted(product.all_features, key=lambda f: [int(p) if p.isdigit() else 0 for p in f.wbs.split(".")])
    return {"features": [f.model_dump(mode="json") for f in features],
            "mine": inbox_lib.mine(settings.project_dir, request_email(request))}


@router.get("/limited/bugs")
def limited_bugs(request: Request):
    """The Bugs page as data: only the bugs a limited person may see (with a WBS reference, or their own; Notes only on
    their own) and the person's own submissions."""
    from .. import contributor
    email = request_email(request)
    doc = bugs_parser.parse(settings.bugs_md) if settings.bugs_md.exists() else bugs_parser._parse_text(_EMPTY_BUGS)
    active, closed = contributor.visible_bugs(doc, inbox_lib.own_item_ids(settings.project_dir, email))
    return {"active": [b.model_dump(mode="json") for b in active], "closed": [b.model_dump(mode="json") for b in closed],
            "mine": inbox_lib.mine(settings.project_dir, email)}


@router.post("/inbox", status_code=201, dependencies=[Depends(_rate_limit)])
@program_write(lambda kw: f"inbox: {kw['req'].type} submitted: {kw['req'].title[:80]}")
def submit_inbox(request: Request, req: InboxSubmit):
    if req.type == inbox_lib.TASK:
        raise HTTPException(status_code=422, detail="Planning tasks are sent from the program's initiatives, not submitted.")
    identity = getattr(request.state, "identity", None)
    if _hub.is_limited(identity) and req.type != "bug" and not _hub.has(identity, "inbox.submit.feature"):
        raise HTTPException(status_code=403, detail="You can report bugs only.")
    actor = request_actor(request)
    who = actor.name if actor else "anonymous"
    try:
        if req.type == "bug":
            item_id, _bug = inbox_lib.file_bug(settings.project_dir, req.title, req.body, who, req.severity, req.wbs)
        else:
            item_id = inbox_lib.write_item(settings.project_dir, req.type, req.title, req.body, who,
                                           req.severity, req.wbs).id
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"id": item_id}


def _contributor_owns(request: Request, item_id: str) -> None:
    """A contributor or reporter reaches an item's screenshot only when it is theirs; staff reach any."""
    if _hub.is_limited(getattr(request.state, "identity", None)):
        try:
            inbox_lib.own_item(settings.project_dir, item_id, request_email(request))
        except inbox_lib.NotSubmitter as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except inbox_lib.InboxError:
            try:    # not waiting for triage: a triaged record, if any, still belongs to its submitter
                inbox_lib.own_triaged(settings.project_dir, item_id, request_email(request))
            except inbox_lib.NotSubmitter as exc:
                raise HTTPException(status_code=403, detail=str(exc))


@router.get("/inbox/mine")
def my_inbox(request: Request):
    """The signed-in person's own submissions with what became of each."""
    _require_program()
    email = request_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="Sign in to see your submissions.")
    return inbox_lib.mine(settings.project_dir, email)


@router.patch("/inbox/{item_id}")
@program_write("inbox {item_id} edited by its submitter")
def edit_inbox_item(request: Request, item_id: str, req: InboxEdit):
    _require_program()
    try:
        item = inbox_lib.update_item(settings.project_dir, item_id, request_email(request),
                                     req.title, req.body, req.severity, req.wbs)
    except inbox_lib.NotSubmitter as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return item.__dict__


@router.delete("/inbox/{item_id}")
@program_write("inbox {item_id} withdrawn by its submitter")
def withdraw_inbox_item(request: Request, item_id: str):
    _require_program()
    try:
        inbox_lib.delete_item(settings.project_dir, item_id, request_email(request))
    except inbox_lib.NotSubmitter as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True}


@router.post("/inbox/{item_id}/screenshot")
@program_write("inbox {item_id} screenshot attached")
def attach_inbox_screenshot(request: Request, item_id: str, file: UploadFile = File(...)):
    _require_program()
    _contributor_owns(request, item_id)
    data = file.file.read(inbox_lib.MAX_ATTACHMENT + 1)
    try:
        return {"file": inbox_lib.attach(settings.project_dir, item_id, data)}
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/inbox/{item_id}/screenshot")
def get_inbox_screenshot(request: Request, item_id: str):
    _require_program()
    _contributor_owns(request, item_id)
    try:
        path = inbox_lib.attachment_path(settings.project_dir, item_id)
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if path is None:
        raise HTTPException(status_code=404, detail="No screenshot")
    return Response(content=path.read_bytes(), media_type=_SCREENSHOT_MIME.get(path.suffix.lower(), "image/png"),
                    headers={"X-Content-Type-Options": "nosniff"})


@router.post("/inbox/{item_id}/promote")
@program_write("inbox {item_id} promoted")
def promote_inbox(request: Request, item_id: str, req: InboxPromote):
    _require_program()
    try:
        return {"became": inbox_lib.promote(settings.project_dir, item_id, req.prefix, req.value)}
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


class BreakoutFeature(BaseModel):
    prefix: str
    name: str
    value: int | None = None
    notes: str = ""


class InboxBreakout(BaseModel):
    features: list[BreakoutFeature] = []
    existing: list[str] = []         # WBS codes of features this project already has, to list under the initiative


@router.post("/inbox/{item_id}/breakout")
@program_write("inbox {item_id} broken out into features")
def breakout_inbox(request: Request, item_id: str, req: InboxBreakout):
    """Resolve a planning task: add the features, list them under the task's initiative in ABOUT.MD, record the task done."""
    _require_program()
    try:
        feats = [NewFeature(wbs_prefix=f.prefix, name=f.name, value=f.value, notes=f.notes) for f in req.features]
        if any(not f.name.strip() for f in req.features):
            raise inbox_lib.InboxError("every feature needs a name")
        return {"became": inbox_lib.breakout(settings.project_dir, item_id, feats, req.existing)}
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/inbox/{item_id}/decline")
@program_write(lambda kw: (f"inbox: duplicate {kw['item_id']} of {kw['req'].duplicate_of}" if kw["req"].duplicate_of
                           else f"inbox: decline {kw['item_id']}: {kw['req'].reason or 'no reason given'}"))
def decline_inbox(request: Request, item_id: str, req: InboxDecline):
    _require_program()
    try:
        inbox_lib.decline(settings.project_dir, item_id, req.reason, req.duplicate_of)
    except inbox_lib.InboxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True}


# ── Program-wide actions ─────────────────────────────────────────────────────

from starlette.concurrency import run_in_threadpool  # noqa: E402
from .. import program_actions                       # noqa: E402
from ..models import ProgramFeatureAction            # noqa: E402


@router.post("/program/features/action")
async def program_feature_action(body: ProgramFeatureAction, request: Request):
    """Set status, owner or flag on features of several projects. Each project is committed on its own;
    the response lists every project's outcome, so a partial success shows which ones did not go through."""
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program actions are only available on the program.")
    action = program_actions.FeatureAction(body.status, body.owner, body.flagged, body.release_headline)
    if action.is_empty() or not body.targets:
        raise HTTPException(status_code=400, detail="Choose features and a change to make.")
    if body.owner is not None and ("|" in body.owner or len(body.owner.splitlines()) > 1):
        raise HTTPException(status_code=400, detail="Owner cannot contain '|' or span multiple lines")
    results = await run_in_threadpool(
        program_actions.run, registry, [(t.project, t.wbs) for t in body.targets], action, request_actor(request))
    return {"results": [r.as_dict() for r in results],
            "ok": all(r.ok for r in results), "failed": sum(not r.ok for r in results)}


@router.post("/program/projects/{key}/resolve-sync")
async def resolve_sync(key: str, request: Request):
    """Unblock a planning branch the default branch cannot merge into: merge it, keeping the
    planning branch's lines where they conflict. The response lists the incoming lines left out."""
    from .. import sync_resolve
    from ..registry import RegistryError
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program actions are only available on the program.")
    identity = getattr(request.state, "identity", None)
    if identity is not None and not _hub.may_manage(identity):
        raise HTTPException(status_code=403, detail="Only hub admins can resolve a sync conflict.")
    if key not in registry:
        raise HTTPException(status_code=404, detail=f"unknown project {key!r}")
    try:
        result = await run_in_threadpool(sync_resolve.keep_planning, registry, key, request_actor(request))
    except RegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return result.as_dict()


# ── Program initiatives: read the rolled-up list; draft, change, send and remove them in the manifest ──

from typing import Literal                                    # noqa: E402
from functools import partial                                 # noqa: E402
from .. import manifest as _manifest                          # noqa: E402
from .. import overview as _overview                          # noqa: E402
from .. import program_drafts                                 # noqa: E402
from ..program_manifest import edit_manifest                  # noqa: E402


class InitiativeAsk(BaseModel):
    project: str
    text: str = ""


class InitiativeMember(BaseModel):
    project: str
    wbs: str


class InitiativeCreate(BaseModel):
    name: str
    kind: Literal["major", "minor"] = "minor"
    draft: bool = True
    goal: str = ""
    success: str = ""
    asks: list[InitiativeAsk] = []
    members: list[InitiativeMember] = []
    aliases: list[str] = []
    excludes: list[str] = []


class InitiativePatch(BaseModel):
    """Only the fields present change; `draft: false` publishes a draft. The name cannot change."""
    kind: Literal["major", "minor"] | None = None
    draft: bool | None = None
    goal: str | None = None
    success: str | None = None
    asks: list[InitiativeAsk] | None = None
    members: list[InitiativeMember] | None = None
    aliases: list[str] | None = None
    excludes: list[str] | None = None
    owner: str | None = None             # reassign the author; the created date never changes


class InitiativeSend(BaseModel):
    projects: list[str] | None = None    # default: every ask that is Drafted or Declined
    ordered: bool = False                # hold an ask until the projects it depends on have defined theirs


def _program_registry(request: Request):
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program initiatives are only available on the program.")
    identity = getattr(request.state, "identity", None)
    if identity is not None and not _hub.may_manage(identity):
        raise HTTPException(status_code=403, detail="Only hub admins can change program initiatives.")
    return registry


def _check_projects(registry, body) -> None:
    named = {a.project for a in (body.asks or [])} | {m.project for m in (body.members or [])} | set(body.excludes or [])
    unknown = sorted(named - set(registry.keys()))
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown project(s): {', '.join(unknown)}")


def _manifest_write(registry, transform, message: str, request: Request) -> dict:
    try:
        written = edit_manifest(registry, transform, message, request_actor(request))
    except _manifest.ManifestError as exc:
        raise HTTPException(status_code=409 if "already exists" in str(exc) else 422, detail=str(exc))
    return {"ok": True, "changed": written.changed, "versioned": written.versioned}


@router.get("/program/initiatives")
async def list_program_initiatives(request: Request, status: str = "", q: str = "", owner: str = ""):
    """Every program initiative with its rolled-up progress. `status` filters (comma separated:
    Draft, Planned, In progress, Complete); Complete ones are only included when asked for, unless `q` or
    `owner` is given. `q` (every word) and `owner` (part of an email) keep the initiatives that match
    themselves or through a member feature, as the program page's search does."""
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program initiatives are only available on the program.")
    rows = await run_in_threadpool(_overview.summarize_all)
    views, error = _overview.unified_initiatives(rows)
    if error:
        raise HTTPException(status_code=500, detail=f"Program initiatives could not be read: {error}")
    searching = bool(q.strip() or owner.strip())
    want = {s.strip().lower() for s in status.split(",") if s.strip()} or (
        {"draft", "planned", "in progress", "complete"} if searching else {"draft", "planned", "in progress"})
    chosen = [v for v in views if v.status.lower() in want]
    if searching:
        hit = {i["name"] for i in _overview.run_search(_overview.search_index(rows, chosen), q, owner)["initiatives"]}
        chosen = [v for v in chosen if v.name in hit]
    return {"initiatives": [v.as_dict() for v in chosen]}


@router.get("/program/search")
async def search_program(q: str = "", owner: str = ""):
    """Search the whole program: initiatives (by name, goal, success, author, or any member feature), and the
    features, open bugs and inbox items that match. `q` needs every word; `owner` is part of an email, the
    feature owner, bug owner, inbox submitter or initiative author. Closed bugs are not searched."""
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program search is only available on the program.")
    rows = await run_in_threadpool(_overview.summarize_all)
    views, error = _overview.unified_initiatives(rows)
    if error:
        raise HTTPException(status_code=500, detail=f"Program initiatives could not be read: {error}")
    return _overview.run_search(_overview.search_index(rows, views), q, owner)


@router.get("/program/initiatives/match")
async def match_program_initiative(name: str = ""):
    """What a new initiative called `name` would join: a program initiative of that name or alias, and
    the projects whose own roadmaps already use it. Lets the New form warn before it merges them."""
    registry = _scope.get_registry()
    if registry is None or _scope.scope_key():
        raise HTTPException(status_code=404, detail="Program initiatives are only available on the program.")
    key = normalize_name(name)
    if not key:
        return {"match": None}
    rows = await run_in_threadpool(_overview.summarize_all)
    views, _error = _overview.unified_initiatives(rows)
    for v in views:
        if key in v.names and not v.separate_of:
            return {"match": {"name": v.name, "declared": v.declared, "draft": v.draft,
                              "alias": normalize_name(v.name) != key, "status": v.status,
                              "projects": v.merged_from}}
    return {"match": None}


@router.post("/program/initiatives", status_code=201)
async def create_program_initiative(body: InitiativeCreate, request: Request):
    registry = _program_registry(request)
    _check_projects(registry, body)
    transform = partial(_manifest.transform_add_initiative, name=body.name, kind=body.kind, draft=body.draft,
                        goal=body.goal, success=body.success, asks=[(a.project, a.text) for a in body.asks],
                        members=[(m.project, m.wbs) for m in body.members], aliases=body.aliases, excludes=body.excludes,
                        owner=request_email(request))
    return await run_in_threadpool(_manifest_write, registry, transform, f"UI: add initiative {body.name}", request)


@router.patch("/program/initiatives/{name:path}")
async def update_program_initiative(name: str, body: InitiativePatch, request: Request):
    registry = _program_registry(request)
    _check_projects(registry, body)
    transform = partial(_manifest.transform_update_initiative, name=name, kind=body.kind, draft=body.draft,
                        goal=body.goal, success=body.success, aliases=body.aliases, excludes=body.excludes,
                        owner=body.owner, asks=None if body.asks is None else [(a.project, a.text) for a in body.asks],
                        members=None if body.members is None else [(m.project, m.wbs) for m in body.members])
    return await run_in_threadpool(_manifest_write, registry, transform, f"UI: update initiative {name}", request)


@router.delete("/program/initiatives/{name:path}")
async def delete_program_initiative(name: str, request: Request):
    """Remove the initiative from the manifest. Planning tasks already sent stay in the projects' inboxes."""
    registry = _program_registry(request)
    return await run_in_threadpool(_manifest_write, registry, partial(_manifest.transform_remove_initiative, name=name),
                                   f"UI: remove initiative {name}", request)


@router.post("/program/initiatives/{name:path}/send")
async def send_program_initiative(name: str, body: InitiativeSend, request: Request):
    """Send each ask's planning task to its project (one commit per project). The response lists every ask's
    outcome, so a partial success shows which projects did not receive theirs."""
    registry = _program_registry(request)
    try:
        results = await run_in_threadpool(program_drafts.send, registry, name, body.projects, body.ordered,
                                          request_actor(request))
    except program_drafts.DraftError as exc:
        raise HTTPException(status_code=404 if "no initiative named" in str(exc) else 422, detail=str(exc))
    return {"results": results, "ok": all(not r["error"] for r in results), "failed": sum(bool(r["error"]) for r in results)}
