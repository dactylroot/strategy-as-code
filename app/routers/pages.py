import json
import re
from fastapi import APIRouter, Request
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..config import settings, full
from ..manifest import normalize_name
from .. import session_store
from ..models import FeatureStatus, BugStatus
from ..parsers import product as product_parser
from ..parsers import about as about_parser
from ..parsers import readme as readme_parser
from ..parsers import bugs as bugs_parser
from .. import structure_check
from ..template_env import templates
from ..versioning import next_release_version, version_rationale
from ..auth import enabled as auth_enabled
from .. import contributor, hub_identity, inbox as inbox_lib
from ..program_write import request_email

router = APIRouter()

_EMPTY_BUGS = bugs_parser._EMPTY_BUGS


def _get_session(request: Request) -> session_store.Session | None:
    return session_store.get(request.headers.get("X-Session-ID"))


def _ctx(request: Request, active_page: str, **kwargs) -> dict:
    s = _get_session(request)
    base = {"active_page": active_page, "auth_enabled": auth_enabled(), "lock_project": settings.lock_project}
    if s:
        return {**base, "app_title": s.title, "is_uploaded": True, **kwargs}
    return {**base, "app_title": settings.app_title, "is_uploaded": settings.is_uploaded, **kwargs}


def _parse_product_about(s: session_store.Session):
    product = product_parser._parse_text(s.get_file("PRODUCT.MD"))
    about   = about_parser._parse_text(s.get_file("ABOUT.MD"))
    return product, about


def _redirect_if_no_project(s) -> RedirectResponse | None:
    if s is None and not settings.product_md.exists():
        return RedirectResponse(url=full("/switch-project"))
    return None


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        product, about = _parse_product_about(s)
    else:
        product = product_parser.parse(settings.product_md)
        about   = about_parser.parse(settings.about_md)

    all_features = product.all_features
    ideas       = [f for f in all_features if f.stage in ("Gap", "Idea")]
    scored      = [f for f in all_features if f.stage == "Scored"]
    in_progress = [f for f in all_features if f.status in (FeatureStatus.in_progress, FeatureStatus.planned)]
    released    = [f for f in all_features if f.status == FeatureStatus.released]

    sa_for_wbs = {
        f.wbs: sa
        for area in product.wbs_areas
        for sa in area.sub_areas
        for f in sa.features
    }
    known_gaps = [
        {"f": f, "sa": sa_for_wbs[f.wbs]}
        for f in all_features
        if f.status == FeatureStatus.gap or f.flagged
    ]

    return templates.TemplateResponse(request, "dashboard.html", _ctx(
        request, "dashboard",
        product=product,
        about=about,
        recent_changelog=about.changelog[:3],
        ideas=ideas,
        scored=scored,
        in_progress_items=in_progress,
        released=released,
        known_gaps=known_gaps,
        sub_areas=[sa for area in product.wbs_areas for sa in area.sub_areas],
    ))


@router.get("/structure", response_class=HTMLResponse)
def structure_page(request: Request):
    import re as _re
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        product = product_parser._parse_text(s.get_file("PRODUCT.MD"))
    else:
        product = product_parser.parse(settings.product_md)

    workflows_data = []
    for m in _re.finditer(r"### ([^\n]+)\n(.*?)(?=\n### |\Z)", product.workflows_md, _re.DOTALL):
        name = m.group(1).strip()
        persona = ""
        desc_lines = []
        for line in m.group(2).strip().splitlines():
            if line.strip().lower().startswith("persona:"):
                persona = line.strip()[len("persona:"):].strip()
            else:
                desc_lines.append(line)
        description = "\n".join(desc_lines).strip()
        workflows_data.append({"persona": persona, "name": name, "description": description})

    users_json = json.dumps([
        {"name": u.name, "description": u.description} for u in product.users
    ])
    workflows_json = json.dumps(workflows_data)
    scope_json = json.dumps([
        {"title": g.title, "items": [{"text": i.text, "complete": i.complete, "wbs": i.wbs or ""} for i in g.items]}
        for g in product.scope_groups
    ])

    wbs_json = json.dumps([
        {"number": a.number, "title": a.title,
         "sub_areas": [{"prefix": sa.wbs_prefix, "title": sa.title, "count": sum(1 for f in sa.features if f.status != FeatureStatus.declined),
                        "done": sum(1 for f in sa.features if f.status in (FeatureStatus.live, FeatureStatus.released)),
                        "features": [{"wbs": f.wbs, "name": f.name, "status": f.stage} for f in sa.features]}
                       for sa in a.sub_areas]}
        for a in product.wbs_areas
    ])
    return templates.TemplateResponse(request, "structure.html", _ctx(
        request, "structure",
        product=product,
        wbs_json=wbs_json,
        alignment=structure_check.check(product),
        users_json=users_json,
        workflows_json=workflows_json,
        scope_json=scope_json,
    ))


@router.get("/registry", response_class=HTMLResponse)
def registry_redirect(request: Request):
    # Registry page was folded into the Feature Registry section at the
    # bottom of the Summary/Dashboard page - keep old links working.
    return RedirectResponse(url=full("/dashboard"))


def _wbs_chart(request: Request) -> dict[str, bytes]:
    """The WBS chart drawn from the current PRODUCT.MD (the session's copy in session mode)."""
    from .. import wbs as wbs_module
    s = _get_session(request)
    if s is not None:
        text = s.files.get("PRODUCT.MD", "")
    elif settings.product_md.exists():
        text = settings.product_md.read_text(encoding="utf-8")
    else:
        raise HTTPException(status_code=404, detail="No PRODUCT.MD")
    try:
        return wbs_module.render(text, settings.project_dir.name)
    except (FileNotFoundError, RuntimeError) as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/wbs.png", include_in_schema=False)
def wbs_chart_png(request: Request):
    return Response(_wbs_chart(request)["png"], media_type="image/png", headers={"Cache-Control": "no-cache"})


@router.get("/wbs.html", include_in_schema=False, response_class=HTMLResponse)
def wbs_chart_html(request: Request):
    return HTMLResponse(_wbs_chart(request)["html"].decode("utf-8"), headers={"Cache-Control": "no-cache"})


@router.get("/product", response_class=HTMLResponse)
def product_redirect(request: Request):
    return RedirectResponse(url=full("/dashboard"))


def _is_contributor(request: Request) -> bool:
    return hub_identity.is_contributor(getattr(request.state, "identity", None))


def _contributor_features(request: Request):
    product = product_parser.parse(settings.product_md)
    features = sorted((f for f in product.all_features if not f.internal),
                      key=lambda f: [int(p) if p.isdigit() else 0 for p in f.wbs.split(".")])
    known = [{"label": f.name, "detail": f"{f.wbs} {f.stage}"} for f in features]
    return templates.TemplateResponse(request, "contributor_features.html", _ctx(
        request, "features", features=features, known_json=contributor.script_json(known),
        mine=inbox_lib.mine(settings.project_dir, request_email(request))))


def _contributor_bugs(request: Request):
    email = request_email(request)
    doc = bugs_parser.parse(settings.bugs_md) if settings.bugs_md.exists() else bugs_parser._parse_text(_EMPTY_BUGS)
    internal = ({f.wbs for f in product_parser.parse(settings.product_md).all_features if f.internal}
                if settings.product_md.exists() else set())
    active, closed = contributor.visible_bugs(doc, inbox_lib.own_item_ids(settings.project_dir, email), internal)
    known = [{"label": b.title, "detail": f"#{b.id} {b.status.value}"} for b in active]
    return templates.TemplateResponse(request, "contributor_bugs.html", _ctx(
        request, "bugs", active=active, closed=closed, known_json=contributor.script_json(known),
        mine=inbox_lib.mine(settings.project_dir, email)))


@router.get("/features", response_class=HTMLResponse)
def features_page(request: Request):
    if _is_contributor(request):
        return _contributor_features(request)
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        product = product_parser._parse_text(s.get_file("PRODUCT.MD"))
    else:
        product = product_parser.parse(settings.product_md)

    all_features = product.all_features
    sub_areas    = [sa for area in product.wbs_areas for sa in area.sub_areas]

    ideas       = [f for f in all_features if f.stage in ("Gap", "Idea")]
    prioritized = sorted(
        [f for f in all_features if f.stage == "Scored"],
        key=lambda f: -(f.priority_score or 0),
    )
    in_progress = sorted(
        [f for f in all_features if f.status in (FeatureStatus.in_progress, FeatureStatus.planned)],
        key=lambda f: (f.priority_score is None, -(f.priority_score or 0)),
    )
    # Review = every completed (Live) feature awaiting UAT. Released is the
    # post-UAT accepted state, reached via the panel's "Approve -> Released"
    # (mirrors the bug lifecycle: Resolved awaits UAT, Closed is accepted).
    # No changelog gate here: a completed feature must never fall off the board
    # just because its sub-area isn't named in a release entry. Matches the
    # dashboard's Review count (product.live_count).
    review      = [f for f in all_features if f.status == FeatureStatus.live]
    released    = [f for f in all_features if f.status == FeatureStatus.released]

    features_json = json.dumps([
        {"wbs": f.wbs, "name": f.name, "status": f.stage, "raw_status": f.status.value,
         "notes": f.notes or "", "value": f.value, "effort": f.effort,
         "flagged": f.flagged, "owner": f.owner or "", "uat_confirmed": f.uat_confirmed,
         "created_at": f.created_at or "", "last_updated": f.last_updated or ""}
        for f in all_features
    ])

    return templates.TemplateResponse(request, "features.html", _ctx(
        request, "features",
        product=product,
        ideas=ideas,
        prioritized=prioritized,
        in_progress=in_progress,
        review=review,
        released=released,
        sub_areas=sub_areas,
        features_json=features_json,
    ))


@router.get("/backlog", response_class=HTMLResponse)
def backlog_redirect(request: Request):
    return RedirectResponse(url=full("/features"))


@router.get("/roadmap", response_class=HTMLResponse)
def roadmap_page(request: Request):
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        product, about = _parse_product_about(s)
    else:
        about   = about_parser.parse(settings.about_md)
        product = product_parser.parse(settings.product_md)

    sub_area_map = {sa.wbs_prefix: sa for area in product.wbs_areas for sa in area.sub_areas}
    wbs_to_prefix = {f.wbs: sa.wbs_prefix for area in product.wbs_areas for sa in area.sub_areas for f in sa.features}

    wbs_to_initiative_idx: dict[str, int] = {
        w: i for i, ini in enumerate(about.initiatives) for w in ini.items
    }
    _in_progress_like = (FeatureStatus.in_progress, FeatureStatus.planned)

    initiative_entries: list[list[dict]] = [[] for _ in about.initiatives]
    other_features: list[dict] = []
    backlog_features: list[dict] = []
    next_release_features: list[dict] = []

    # Sub-areas touched by any initiative are "actively planned" - Live features
    # in those sub-areas belong in Next Release even if the feature itself
    # isn't individually initiative-tagged.
    initiative_prefixes = {
        wbs_to_prefix[w] for ini in about.initiatives for w in ini.items if w in wbs_to_prefix
    }

    # Include Live features from any sub-area named in the in-progress changelog entry.
    # These shipped as part of the pending release but are no longer in the roadmap sections.
    ip_changelog = next((e for e in about.changelog if e.in_progress), None)
    ip_changelog_sa_prefixes: set[str] = set()
    if ip_changelog:
        for group in ip_changelog.groups:
            prefix = group.label.split(" ", 1)[0]
            ip_changelog_sa_prefixes.add(prefix)
    _next_release_prefixes = initiative_prefixes | ip_changelog_sa_prefixes

    for area in product.wbs_areas:
        for sa in area.sub_areas:
            for feat in sa.features:
                entry = {"f": feat, "sa_prefix": sa.wbs_prefix, "sa_title": sa.title}
                if feat.status == FeatureStatus.live:
                    if sa.wbs_prefix in _next_release_prefixes:
                        next_release_features.append(entry)
                    continue
                if feat.status == FeatureStatus.released:
                    continue
                idx = wbs_to_initiative_idx.get(feat.wbs)
                if idx is not None:
                    initiative_entries[idx].append(entry)
                elif feat.status in _in_progress_like:
                    other_features.append(entry)
                else:
                    backlog_features.append(entry)

    # Sort backlog: descending priority score, then by stage (Scored > Idea > Gap)
    _stage_rank = {"Scored": 0, "Idea": 1, "Gap": 2}
    backlog_sorted = sorted(
        backlog_features,
        key=lambda e: (-(e["f"].priority_score or 0), _stage_rank.get(e["f"].stage, 99)),
    )

    all_features_by_wbs = {
        f.wbs: f
        for area in product.wbs_areas
        for sa in area.sub_areas
        for f in sa.features
    }
    _live_done = (FeatureStatus.live, FeatureStatus.released)

    initiatives_display: list[dict] = []
    for idx, ini in enumerate(about.initiatives):
        ini_wbs = set(ini.items)
        completed_wbs = [w for w in ini_wbs if (f := all_features_by_wbs.get(w)) and f.status in _live_done]
        live_count = len(completed_wbs)
        total = len(ini_wbs)
        initiatives_display.append({
            "name":          ini.name,
            "kind":          ini.kind,
            "id":            re.sub(r"[^a-z0-9]+", "-", ini.name.lower()).strip("-"),
            "features":      initiative_entries[idx],
            "completed_wbs": completed_wbs,
            "total":         total,
            "live_count":    live_count,
            "all_complete":  total > 0 and live_count == total,
        })

    initiatives_display.sort(key=lambda d: d["name"].lower())

    bl_section = about.roadmap_section("Backlog")
    freeform_backlog = bl_section.items if bl_section else []
    next_ver   = next_release_version(about, product)
    ver_reason = version_rationale(about, product)

    return templates.TemplateResponse(request, "roadmap.html", _ctx(
        request, "roadmap",
        product=product,
        about=about,
        sub_area_map=sub_area_map,
        other_features=other_features,
        next_release_features=next_release_features,
        initiatives_display=initiatives_display,
        backlog_sorted=backlog_sorted,
        freeform_backlog=freeform_backlog,
        next_version=next_ver,
        version_rationale=ver_reason,
        sub_areas=[sa for area in product.wbs_areas for sa in area.sub_areas],
    ))


@router.get("/readme", response_class=HTMLResponse)
def readme_page(request: Request):
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        import markdown as md
        content = md.markdown(s.get_file("README.MD") or "", extensions=["tables", "fenced_code"])
    else:
        content = readme_parser.render(settings.readme_md)
    return templates.TemplateResponse(request, "readme.html", _ctx(request, "readme", readme_html=content))


@router.get("/about", response_class=HTMLResponse)
def about_page(request: Request):
    s = _get_session(request)
    import markdown as md
    if s:
        text = s.get_file("ABOUT.MD") or ""
    else:
        text = settings.about_md.read_text(encoding="utf-8") if settings.about_md.exists() else ""
    content = md.markdown(text, extensions=["tables", "fenced_code", "nl2br"])
    return templates.TemplateResponse(request, "about.html", _ctx(request, "about", about_html=content))


@router.get("/inbox", response_class=HTMLResponse)
def inbox_page(request: Request):
    from .. import inbox as inbox_lib
    from .. import scope
    if not scope.scope_key():
        return RedirectResponse(url=full("/dashboard"))
    items = inbox_lib.list_items(settings.project_dir)
    product = product_parser.parse(settings.product_md) if settings.product_md.exists() else None
    sub_areas = [sa for area in product.wbs_areas for sa in area.sub_areas] if product else []
    # For a planning task's break-out editor: the features that could be linked, and per task what the initiative
    # already lists here (so it is not suggested again) and the hint this project was given.
    features = [{"wbs": f.wbs, "name": f.name, "status": f.stage, "notes": (f.notes or "").replace("<br>", " ")}
                for f in (product.all_features if product else [])]
    listed: dict[str, list[str]] = {}
    if settings.about_md.exists():
        for ini in about_parser.parse(settings.about_md).initiatives:
            listed[normalize_name(ini.name)] = list(ini.items)
    tasks = {}
    for i in items:
        if i.kind == inbox_lib.TASK:
            hint = next((l.split(":", 1)[1].strip() for l in i.body.splitlines() if l.startswith("Your part:")), "")
            tasks[i.id] = {"listed": listed.get(normalize_name(i.initiative), []), "hint": hint}
    return templates.TemplateResponse(request, "inbox.html", _ctx(
        request, "inbox", items=items, sub_areas=sub_areas, features=features, tasks=tasks,
        stale_days=inbox_lib.STALE_DAYS, archive_days=inbox_lib.ARCHIVE_DAYS))


@router.get("/bugs", response_class=HTMLResponse)
def bugs_page(request: Request):
    if _is_contributor(request):
        return _contributor_bugs(request)
    s = _get_session(request)
    if (r := _redirect_if_no_project(s)):
        return r
    if s:
        doc     = bugs_parser._parse_text(s.get_file("BUGS.MD") or _EMPTY_BUGS)
        product = product_parser._parse_text(s.get_file("PRODUCT.MD"))
    else:
        doc     = bugs_parser.parse(settings.bugs_md)
        product = product_parser.parse(settings.product_md)

    sub_areas = [sa for area in product.wbs_areas for sa in area.sub_areas]
    open_bugs          = [b for b in doc.active if b.status == BugStatus.open]
    investigating_bugs = [b for b in doc.active if b.status == BugStatus.investigating]
    resolved_bugs      = [b for b in doc.active if b.status == BugStatus.resolved]

    return templates.TemplateResponse(request, "bugs.html", _ctx(
        request, "bugs",
        doc=doc,
        open_bugs=open_bugs,
        investigating_bugs=investigating_bugs,
        resolved_bugs=resolved_bugs,
        sub_areas=sub_areas,
    ))


@router.get("/switch-project", response_class=HTMLResponse)
def switch_project_page(request: Request):
    import re as _re
    project_title = settings.app_title
    try:
        text = settings.product_md.read_text(encoding="utf-8")
        m = _re.match(r"^# (.+)", text)
        if m:
            raw = m.group(1).strip()
            project_title = _re.sub(r"\s*[-–]\s*(Product\s+)?Overview\s*$", "", raw, flags=_re.IGNORECASE).strip()
    except Exception:
        pass
    _src = settings.project_dir if not settings.is_uploaded else None
    return templates.TemplateResponse(request, "switch_project.html", _ctx(
        request, "switch",
        project_title=project_title,
        source_path=str(_src) if _src else None,
        source_parent=str(_src.parent) if _src else None,
        recent_projects=settings.recent_projects,
    ))
