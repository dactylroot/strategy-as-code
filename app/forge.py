"""The git forge the planning repositories live on: GitHub or Forgejo (Gitea API), one per deployment.

Everything that talks to the forge beyond plain git - pull requests, the bug-to-issue mirror, screenshot assets, webhook
signatures, and the credential git itself presents - asks this module, so the rest of the app does not know which forge it
runs against. GitHub is the default and its requests are unchanged.

Environment (all optional for GitHub):

  FORGE_KIND         github (default) or forgejo
  FORGE_URL          the forge's web address, e.g. https://forge.example.com (default https://github.com)
  FORGE_API_URL      the REST API root (default https://api.github.com, or <FORGE_URL>/api/v1 for forgejo)
  FORGE_UPLOADS_URL  GitHub's release-asset upload host (default https://uploads.github.com); unused by forgejo
  FORGE_HOSTS        extra host names or ssh aliases that mean this forge in a repository URL (comma separated)
  FORGE_TLS_VERIFY   true (default), false, or the path of a CA bundle, for the API and for git
  GIT_USERNAME       the user name sent with GIT_TOKEN over HTTPS (default x-access-token, GitHub's)
  GIT_TOKEN          the access token (also read by entrypoint.sh and registry.py)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx

GITHUB_WEB = "https://github.com"
GITHUB_API = "https://api.github.com"
GITHUB_UPLOADS = "https://uploads.github.com"

_URL_RE = re.compile(r"^(?:https?|ssh|git)://(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?/(?P<owner>[\w.-]+)/(?P<name>[\w.-]+?)(?:\.git)?/?$")
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^/:\s]+):(?P<owner>[\w.-]+)/(?P<name>[\w.-]+?)(?:\.git)?/?$")

# Severity labels on mirrored issues: GitHub creates a label by name on first use, Forgejo needs it to exist first.
_LABEL_COLORS = {"severity-critical": "b60205", "severity-high": "d93f0b", "severity-medium": "fbca04", "severity-low": "0e8a16"}
_DEFAULT_LABEL_COLOR = "ededed"


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class Forge:
    """GitHub, and the base of every other forge."""

    kind = "github"
    list_page_size = 100
    short_page_is_last = True        # a page shorter than requested is the last one (a forge may cap the page size below the request)

    def __init__(self, web_url: str = GITHUB_WEB, api_url: str = GITHUB_API, uploads_url: str = GITHUB_UPLOADS, *,
                 hosts: frozenset[str] = frozenset(), verify: bool | str = True, username: str = "x-access-token") -> None:
        self.web_url = web_url.rstrip("/")
        self.api_url = api_url.rstrip("/")
        self.uploads_url = uploads_url.rstrip("/")
        self.verify = verify
        self.username = username or "x-access-token"
        self.extra_hosts = frozenset(h.lower() for h in hosts if h)
        self.hosts = frozenset({_host(self.web_url), *self.extra_hosts} - {""})     # every name a repository URL may use for this forge
        if self.web_url == GITHUB_WEB:
            self.hosts |= {"www.github.com"}

    @property
    def host(self) -> str:
        """The host name of the forge's web address."""
        return _host(self.web_url)

    # ── identity of a repository ─────────────────────────────────────────────
    def repo_ref(self, url: str) -> tuple[str, str] | None:
        """(owner, name) when `url` is a repository on this forge (https, ssh:// or scp-style), else None."""
        url = (url or "").strip()
        m = _URL_RE.match(url) or _SCP_RE.match(url)
        if not m or m.group("host").lower() not in self.hosts:
            return None
        return m.group("owner"), m.group("name")

    # ── how git itself authenticates ─────────────────────────────────────────
    def git_config(self, token: str) -> list[tuple[str, str]]:
        """(key, value) pairs for git's GIT_CONFIG_* environment: the credential for this forge's https URLs, and its TLS trust."""
        if not token:
            return []
        basic = base64.b64encode(f"{self.username}:{token}".encode()).decode()
        bases = [self.web_url] + [f"https://{h}" for h in sorted(self.extra_hosts) if h != _host(self.web_url)]
        pairs: list[tuple[str, str]] = []
        for base in bases:
            pairs.append((f"http.{base}/.extraheader", f"Authorization: basic {basic}"))
            if isinstance(self.verify, str):
                pairs.append((f"http.{base}/.sslCAInfo", self.verify))
            elif self.verify is False:
                pairs.append((f"http.{base}/.sslVerify", "false"))
        return pairs

    # ── REST API ─────────────────────────────────────────────────────────────
    def auth_headers(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def http_kwargs(self) -> dict:
        """Extra httpx arguments; empty unless TLS verification was changed, so default calls are exactly the plain ones."""
        return {} if self.verify is True else {"verify": self.verify}

    def client(self, token: str) -> httpx.Client:
        return httpx.Client(base_url=self.api_url, timeout=10.0, headers={**self.auth_headers(token), "X-GitHub-Api-Version": "2022-11-28"},
                            **self.http_kwargs())

    # ── pull requests ────────────────────────────────────────────────────────
    def open_pulls(self, client: httpx.Client, owner: str, repo: str, branch: str, base: str) -> list[dict]:
        """The open pull requests from `branch` into `base`."""
        r = client.get(f"/repos/{owner}/{repo}/pulls", params={"head": f"{owner}:{branch}", "base": base, "state": "open"})
        r.raise_for_status()
        return r.json()

    def create_pull_json(self, branch: str, base: str, title: str, body: str) -> dict:
        return {"title": title, "head": branch, "base": base, "body": body}

    # ── issues ───────────────────────────────────────────────────────────────
    def issue_list_params(self, page: int) -> dict:
        return {"state": "all", "per_page": self.list_page_size, "page": page}

    def close_issue_json(self) -> dict:
        return {"state": "closed", "state_reason": "completed"}

    def create_issue_json(self, repo: str, token: str, title: str, body: str, labels: list[str]) -> dict:
        return {"title": title, "body": body, "labels": labels}

    # ── release assets (screenshot storage) ──────────────────────────────────
    def upload_asset(self, repo: str, release_id: int, token: str, name: str, mime: str, data: bytes) -> httpx.Response:
        return httpx.post(f"{self.uploads_url}/repos/{repo}/releases/{release_id}/assets", params={"name": name}, content=data,
                          headers={**self.auth_headers(token), "Content-Type": mime}, timeout=30.0, **self.http_kwargs())

    # ── webhooks ─────────────────────────────────────────────────────────────
    _SIGNATURES: tuple[tuple[str, str], ...] = (("X-Hub-Signature-256", "sha256="),)

    def signature_ok(self, secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
        """Constant-time check of the delivery's HMAC-SHA256 signature against `secret`."""
        if not secret:
            return False
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        for name, prefix in self._SIGNATURES:
            value = headers.get(name)
            if value and value.startswith(prefix) and hmac.compare_digest(expected, value[len(prefix):]):
                return True
        return False

    def is_ping(self, headers: Mapping[str, str]) -> bool:
        return headers.get("X-GitHub-Event") == "ping"


class Forgejo(Forge):
    """Forgejo (and Gitea): the same operations through its /api/v1."""

    kind = "forgejo"
    list_page_size = 50              # the server caps a page (50 by default) below larger requests, so only an empty page ends a listing
    short_page_is_last = False

    def __init__(self, web_url: str, api_url: str = "", **kw) -> None:
        super().__init__(web_url, api_url or f"{web_url.rstrip('/')}/api/v1", "", **kw)

    def auth_headers(self, token: str) -> dict:
        return {"Authorization": f"token {token}", "Accept": "application/json"}

    def client(self, token: str) -> httpx.Client:
        return httpx.Client(base_url=self.api_url, timeout=10.0, headers=self.auth_headers(token), **self.http_kwargs())

    def open_pulls(self, client: httpx.Client, owner: str, repo: str, branch: str, base: str) -> list[dict]:
        # The pull request list takes no head or base filter, so page through the open ones and pick the branch's.
        found: list[dict] = []
        page = 1
        while True:
            r = client.get(f"/repos/{owner}/{repo}/pulls", params={"state": "open", "limit": self.list_page_size, "page": page})
            r.raise_for_status()
            items = r.json()
            if not items:
                return found
            found += [p for p in items if (p.get("head") or {}).get("ref") == branch and (p.get("base") or {}).get("ref") == base]
            page += 1

    def issue_list_params(self, page: int) -> dict:
        return {"state": "all", "type": "issues", "limit": self.list_page_size, "page": page}

    def close_issue_json(self) -> dict:
        return {"state": "closed"}

    def _label_ids(self, repo: str, token: str, names: list[str]) -> list[int]:
        """Ids of the labels `names`, creating any that do not exist yet (Forgejo takes label ids, not names, when an issue is made)."""
        if not names:
            return []
        headers, kw = self.auth_headers(token), self.http_kwargs()
        have: dict[str, int] = {}
        page = 1
        while True:
            r = httpx.get(f"{self.api_url}/repos/{repo}/labels", params={"limit": self.list_page_size, "page": page}, headers=headers, timeout=10.0, **kw)
            r.raise_for_status()
            items = r.json()
            if not items:
                break
            have.update({item["name"]: item["id"] for item in items})
            page += 1
        ids = []
        for name in names:
            if name not in have:
                made = httpx.post(f"{self.api_url}/repos/{repo}/labels", json={"name": name, "color": _LABEL_COLORS.get(name, _DEFAULT_LABEL_COLOR)},
                                  headers=headers, timeout=10.0, **kw)
                made.raise_for_status()
                have[name] = made.json()["id"]
            ids.append(have[name])
        return ids

    def create_issue_json(self, repo: str, token: str, title: str, body: str, labels: list[str]) -> dict:
        return {"title": title, "body": body, "labels": self._label_ids(repo, token, labels)}

    def upload_asset(self, repo: str, release_id: int, token: str, name: str, mime: str, data: bytes) -> httpx.Response:
        # The upload goes to the API host itself, as a multipart form with the file in `attachment`.
        return httpx.post(f"{self.api_url}/repos/{repo}/releases/{release_id}/assets", params={"name": name},
                          files={"attachment": (name, data, mime)}, headers=self.auth_headers(token), timeout=30.0, **self.http_kwargs())

    _SIGNATURES = (("X-Forgejo-Signature", ""), ("X-Gitea-Signature", ""), ("X-Hub-Signature-256", "sha256="))

    def is_ping(self, headers: Mapping[str, str]) -> bool:
        return False                 # a test delivery is an ordinary push event


def _verify_setting(raw: str) -> bool | str:
    raw = (raw or "").strip()
    if raw.lower() in ("", "1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    return raw                       # the path of a CA bundle


def get_forge(env: Mapping[str, str] | None = None) -> Forge:
    """The configured forge. Read on every call, so a test or a restart with new settings needs no cache to clear."""
    env = os.environ if env is None else env
    kind = (env.get("FORGE_KIND") or "github").strip().lower()
    hosts = frozenset(h.strip() for h in (env.get("FORGE_HOSTS") or "").split(",") if h.strip())
    common = dict(hosts=hosts, verify=_verify_setting(env.get("FORGE_TLS_VERIFY", "")), username=env.get("GIT_USERNAME") or "x-access-token")
    web = (env.get("FORGE_URL") or "").strip()
    api = (env.get("FORGE_API_URL") or "").strip()
    if kind == "github":
        return Forge(web or GITHUB_WEB, api or GITHUB_API, (env.get("FORGE_UPLOADS_URL") or "").strip() or GITHUB_UPLOADS, **common)
    if kind in ("forgejo", "gitea"):
        if not web:
            raise ValueError("FORGE_URL is required when FORGE_KIND is forgejo")
        return Forgejo(web, api, **common)
    raise ValueError(f"FORGE_KIND must be github or forgejo, not {kind!r}")
