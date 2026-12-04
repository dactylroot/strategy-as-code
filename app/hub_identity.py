"""Identity and capabilities from the RevOps hub.

In hub mode (`hub_auth_url` set) the only identity this app accepts is the hub's own answer to
`GET /internal/auth?app=strategy`, asked by this server with the browser's session cookie forwarded, or a token the
hub signed for an app's server (see planning_token). Headers a client sends for identity (`X-Host-User`,
`X-User-Email`, `X-App-Role`) are ignored, so nothing depends on a proxy stripping them.

The hub decides who holds what: it answers with a set of capabilities and this app enforces them, never interpreting
a role name. `planning.read`, `planning.write` and `planning.manage` are the editor's: read, edit and triage, and
manage the program manifest. The limited capabilities (`features.read`, `bugs.read.limited`, `about.read`,
`inbox.read.own`, `inbox.submit`, `inbox.edit.own`) are what a project's contributors and reporters hold: each route
below names the capability that opens it, so a new endpoint is closed to a person until it is listed. The `role` on an
identity is only the hub's label for display.
The hub is asked on every request, with a few seconds of caching per cookie, so a revoked grant stops working within
the TTL. Any hub failure denies access.
"""
from __future__ import annotations
import re
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request

from .config import settings

CACHE_SECONDS = 5.0
_READ_ONLY_POSTS = {"/api/markdown/preview"}   # POSTs that change nothing

# What a limited person may call, as (capability, method, path below /p/<project>). Everything else is refused.
# Ownership of an inbox item is checked by the endpoint.
_ITEM = r"[A-Za-z0-9._-]+"
LIMITED_ROUTES = (
    ("features.read", "GET", re.compile(r"/features")),
    ("bugs.read.limited", "GET", re.compile(r"/bugs")),
    ("features.read", "GET", re.compile(r"/api/limited/features")),
    ("bugs.read.limited", "GET", re.compile(r"/api/limited/bugs")),
    ("about.read", "GET", re.compile(r"/api/about/html")),
    ("inbox.read.own", "GET", re.compile(r"/api/inbox/mine")),
    ("inbox.read.own", "GET", re.compile(rf"/api/inbox/{_ITEM}/screenshot")),
    ("inbox.submit", "POST", re.compile(r"/api/inbox")),
    ("inbox.submit", "POST", re.compile(rf"/api/inbox/{_ITEM}/screenshot")),
    ("inbox.edit.own", "PATCH", re.compile(rf"/api/inbox/{_ITEM}")),
    ("inbox.edit.own", "DELETE", re.compile(rf"/api/inbox/{_ITEM}")),
)

_cache: dict[tuple[str, str | None, str | None], tuple[float, "Verdict"]] = {}


@dataclass(frozen=True)
class Identity:
    email: str
    role: str                       # the hub's label for the person's role, for display only
    view_only: bool = False         # a hub administrator viewing as this person (View As): reads only, nothing may change
    capabilities: frozenset = frozenset()

    @property
    def name(self) -> str:
        return self.email


@dataclass(frozen=True)
class Verdict:
    status: int                      # 200 allowed, 401 sign in, 403 no access, 503 hub unreachable
    identity: Identity | None = None


def enabled() -> bool:
    return bool(settings.hub_auth_url)


def has(identity: Identity | None, capability: str) -> bool:
    return identity is not None and capability in identity.capabilities


def may_write(identity: Identity) -> bool:
    return has(identity, "planning.write")


def may_manage(identity: Identity) -> bool:
    return has(identity, "planning.manage")


def is_contributor(identity: Identity | None) -> bool:
    """Sees the project's Features and Bugs pages in their limited form."""
    return has(identity, "bugs.read.limited")


def is_limited(identity: Identity | None) -> bool:
    """Held to the table of routes instead of the read/write split: no right to read everything."""
    return identity is not None and not has(identity, "planning.read")


def route_allowed(identity: Identity, method: str, tail: str) -> bool:
    """Whether a limited person may make this request; `tail` is the path below /p/<project>."""
    tail = tail.rstrip("/") or "/"
    return any(cap in identity.capabilities and method == m and pattern.fullmatch(tail)
               for cap, m, pattern in LIMITED_ROUTES)


def is_write(method: str, path: str) -> bool:
    """Whether a request changes anything. Anything but a plain read is a write, except the markdown preview."""
    if method in ("GET", "HEAD", "OPTIONS"):
        return False
    tail = "/api/" + path.split("/api/", 1)[1] if "/api/" in path else path
    return tail not in _READ_ONLY_POSTS


def _auth_url(project: str | None, view_as: str | None = None) -> str:
    """The hub's auth URL, asking about one project when the request is for one: the hub answers `contributor`
    for a Power User of that project's app only. With `view_as` the hub answers for that person, to a hub administrator."""
    query = {k: v for k, v in (("project", project), ("as", view_as)) if v}
    if not query:
        return settings.hub_auth_url
    return settings.hub_auth_url + ("&" if "?" in settings.hub_auth_url else "?") + urlencode(query)


def _origin(url: str) -> str:
    """scheme://host[:port] of a URL, lowercased, or '' when it has none."""
    m = re.match(r"^(https?)://([^/?#]+)", url or "", re.IGNORECASE)
    return f"{m.group(1)}://{m.group(2)}".lower() if m else ""


def refuse_cross_site_writes(request: Request) -> None:
    """Dependency of the API router: in hub mode, a write must come from this site's own pages.

    The hub's session cookie is SameSite=Lax, which keeps other websites out but not another page on the same
    site, and not every write endpoint needs a body a form cannot send. So the browser's own statement of where
    a request came from decides: `Sec-Fetch-Site` of `same-origin` (or `none`, a typed address) is let through and
    anything else is refused. A browser too old to send it still sends `Origin` with a POST, which must be this
    server's own origin or the host's (the Renewals proxy hides the public host from this server, so the host's
    home page origin is the other one accepted, and TRUSTED_ORIGINS adds any others, such as a staging host
    reached by address over plain http, where browsers do not send Sec-Fetch-Site). A request with neither header is no browser, and carries no
    cookie it did not choose to send."""
    if not enabled() or request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        if site.lower() in ("same-origin", "none"):
            return
        raise HTTPException(status_code=403, detail="Cross-site requests are not accepted.")
    origin = request.headers.get("origin")
    if origin is None:
        return
    allowed = {_origin(str(request.base_url)), _origin(settings.host_home_url),
               *(_origin(o.strip()) for o in settings.trusted_origins.split(","))}
    if _origin(origin) in allowed - {""}:
        return
    raise HTTPException(status_code=403, detail="Cross-site requests are not accepted.")


async def lookup(cookie_header: str | None, project: str | None = None, view_as: str | None = None) -> Verdict:
    """The hub's verdict on this cookie. `view_as` (the X-View-As header) is a hub administrator viewing as that person: the
    answer is theirs and carries `view_only`. A hub that does not mark the answer view only (one that predates View As would
    answer with the administrator's own identity) is refused, so a viewed session can never be taken for a real one."""
    if not cookie_header:
        return Verdict(401)
    view_as = view_as.strip().lower() if view_as else None
    now = time.monotonic()
    cache_key = (cookie_header, project, view_as)
    hit = _cache.get(cache_key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(_auth_url(project, view_as), headers={"cookie": cookie_header})
    except httpx.HTTPError:
        return Verdict(503)               # fail closed, and do not cache an outage
    if resp.status_code == 200:
        email = resp.headers.get("X-User-Email", "").strip().lower()
        role = resp.headers.get("X-App-Role", "").strip().lower()
        view_only = resp.headers.get("X-View-Only", "").strip() == "1"
        caps = frozenset(c.strip() for c in resp.headers.get("X-Capabilities", "").split(",") if c.strip())
        if view_as and not (view_only and email == view_as):
            verdict = Verdict(403)
        else:
            verdict = Verdict(200, Identity(email, role, view_only, caps)) if email and caps else Verdict(403)
    elif resp.status_code in (401, 403):
        verdict = Verdict(resp.status_code)
    else:
        return Verdict(503)
    if len(_cache) > 1000:
        _cache.clear()
    _cache[cache_key] = (now, verdict)
    return verdict
