import os
import re
import figtion
from . import scope
from pathlib import Path
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    project_dir: Path = Path("/project")
    app_title: str = "Project Docs"
    git_user_name: str = "strategy-as-code"
    git_user_email: str = "noreply@strategy-as-code"
    source_path: str = ""  # Optional human-readable host path shown in the UI
    base_path: str = ""  # URL prefix this app is served under, e.g. "/strategy"
    auth_introspect_url: str = ""  # Host session-introspection endpoint; enables auth passthrough
    host_login_url: str = ""  # Host's login entry point; redirect target in passthrough mode
    host_home_url: str = ""  # Host's home page; the Program overview title links back to it when set
    embed_chrome: bool = False  # When True, hide this app's own sidebar/nav (host provides its own)
    forge_repo: str = Field("", validation_alias=AliasChoices("forge_repo", "github_repo"))  # FORGE_REPO, or the old GITHUB_REPO; host-registered "owner/repo" (on the configured forge: GitHub or Forgejo) for the bug-report issue mirror below,
                           # e.g. "dactylroot/t3-renewals-manager" - same pattern as
                           # auth_introspect_url/host_login_url: an embedding host declares this
                           # via its own docker-compose env vars, and its mere presence enables
                           # the feature (see forge_issues.py).

    # ── Content git-sync (writes to a dedicated branch, never main/staging) ──
    git_sync_enabled: bool = False
    git_sync_branch: str = "content-sync"
    git_sync_remote: str = "content-sync-origin"
    # Screenshots are never committed to a project's branches: standalone ones are uploaded as
    # Release assets on the forge (see forge_issues.py), program projects keep theirs on refs/planning/assets (see assets.py).
    program_manifest: str = ""  # path to a PROGRAM.MD; enables /p/<key>/ project-scoped routes
    program_manifest_repo: str = ""    # or: a git repository holding PROGRAM.MD, cloned and written by the service
    program_manifest_path: str = "PROGRAM.MD"   # where the manifest is in that repository
    program_manifest_branch: str = ""  # its branch; empty = the repository's default branch
    hub_auth_url: str = ""           # RevOps hub /internal/auth?app=strategy; enables hub identity and roles
    hub_planning_public_key: str = ""  # the hub's token signing key (base64url Ed25519, hub /internal/planning-key); enables X-Planning-Token
    trusted_origins: str = ""        # comma-separated origins whose browser writes are accepted in hub mode, for a host reached
                                     # over plain http (no Sec-Fetch-Site is sent there), e.g. "http://172.30.0.4"
    program_poll_seconds: int = 45   # background refresh of every member project; 0 disables
    program_nested_depth: int = 3    # levels of program-within-program to follow; 0 turns nesting off
    program_sweep_seconds: int = 86400  # archive stale inbox items in every member project; 0 disables
    webhook_secret: str = ""         # push webhook secret (GitHub, Forgejo or Gitea); empty disables POST /hooks/refresh
    git_sync_paths: str = "PRODUCT.MD,ABOUT.MD,BUGS.MD,README.MD"
    git_sync_poll_seconds: int = 30
    git_token: str = ""  # Same token entrypoint.sh seeds into the HTTPS credential store;
                         # reused here as the forge's REST API token for forge_issues.py and pullrequest.py.

    model_config = {"env_prefix": ""}


# ── Deployment config (figtion YAML, same pattern as auth.py) ─────────────
_SERVER_CONFIG_PATH = Path(os.environ.get(
    "SERVER_CONFIG",
    Path.home() / ".config" / "strategy-as-code" / "server.yml",
))
_SERVER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)

_deploy = figtion.Config(
    filepath=str(_SERVER_CONFIG_PATH),
    defaults={
        "project_dir": "",      # absolute path; overrides PROJECT_DIR env var
        "lock_project": False,  # disable Switch Project UI when True
        "app_title": "",        # override title; empty = read from PRODUCT.MD
        "program_manifest": "", # path to a PROGRAM.MD; overrides PROGRAM_MANIFEST env var
    },
    verbose=False,
)

_base = Settings()

def _title_from_product_md(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
        m = re.match(r"^# (.+)", text)
        raw = m.group(1).strip() if m else ""
        return re.sub(r"\s*[-–]\s*(Product\s+)?Overview\s*$", "", raw, flags=re.IGNORECASE).strip() or None
    except Exception:
        return None

# Effective startup project dir: server.yml > PROJECT_DIR env var
_startup_dir: Path = _base.project_dir
if _deploy["project_dir"]:
    _d = Path(str(_deploy["project_dir"])).expanduser().resolve()
    if _d.exists():
        _startup_dir = _d

# Runtime-mutable state lives outside the frozen Settings model
_runtime_project_dir: Path | None = _startup_dir if _startup_dir != _base.project_dir else None

# Effective startup title: server.yml > APP_TITLE env var > PRODUCT.MD
if _deploy["app_title"]:
    _runtime_app_title: str | None = str(_deploy["app_title"])
elif "APP_TITLE" in os.environ:
    _runtime_app_title = None
else:
    _runtime_app_title = _title_from_product_md(_startup_dir / "PRODUCT.MD") or _startup_dir.name

_recent_projects: list[dict] = []  # {"path": str, "title": str, "uploaded": bool}
_is_uploaded: bool = False


def _deploy_value(key: str, default=""):
    try:
        return _deploy[key]
    except KeyError:
        return default


def _effective_project_dir() -> Path:
    scoped = scope.scoped_dir()
    if scoped is not None:
        return scoped
    return _runtime_project_dir or _base.project_dir


def _effective_app_title() -> str:
    scoped = scope.scoped_dir()
    if scoped is not None:
        return _title_from_product_md(scoped / "PRODUCT.MD") or scope.scope_key() or ""
    return _runtime_app_title or _base.app_title


def switch_project(new_dir: Path, *, uploaded: bool = False) -> None:
    global _runtime_project_dir, _runtime_app_title, _recent_projects, _is_uploaded
    resolved = new_dir.resolve()
    if not (resolved / "PRODUCT.MD").exists():
        raise ValueError(f"PRODUCT.MD not found in {resolved}")
    old_path     = str(_effective_project_dir())
    old_title    = _effective_app_title()
    old_uploaded = _is_uploaded
    # Derive title from new PRODUCT.MD
    _runtime_app_title = _title_from_product_md(resolved / "PRODUCT.MD") or resolved.name
    # Update recent list: deduplicate by title (same title = same project)
    _recent_projects = [
        r for r in _recent_projects
        if r["title"] != old_title and r["path"] != str(resolved)
    ]
    _recent_projects.insert(0, {"path": old_path, "title": old_title, "uploaded": old_uploaded})
    _recent_projects = _recent_projects[:5]
    _is_uploaded = uploaded
    _runtime_project_dir = resolved


# Proxy object so all consumers can still use `settings.product_md` etc.
class _SettingsProxy:
    @property
    def project_dir(self) -> Path:
        return _effective_project_dir()

    @property
    def app_title(self) -> str:
        return _effective_app_title()

    @property
    def product_md(self) -> Path:
        return self.project_dir / "PRODUCT.MD"

    @property
    def about_md(self) -> Path:
        return self.project_dir / "ABOUT.MD"

    @property
    def readme_md(self) -> Path:
        # Projects spell it README.MD or README.md; the filesystem here is case sensitive.
        for name in ("README.MD", "README.md", "Readme.md"):
            if (self.project_dir / name).exists():
                return self.project_dir / name
        return self.project_dir / "README.MD"

    @property
    def docs_dir(self) -> Path:
        return self.project_dir / "docs"

    @property
    def bugs_md(self) -> Path:
        return self.project_dir / "BUGS.MD"

    @property
    def git_user_name(self) -> str:
        return _base.git_user_name

    @property
    def git_user_email(self) -> str:
        return _base.git_user_email

    @property
    def source_path(self) -> str:
        return _base.source_path or str(self.project_dir)

    def get_project_dir(self) -> Path:
        return self.project_dir

    @property
    def is_uploaded(self) -> bool:
        return _is_uploaded

    @property
    def recent_projects(self) -> list[dict]:
        return _recent_projects

    @property
    def lock_project(self) -> bool:
        return bool(_deploy["lock_project"])

    @property
    def base_path(self) -> str:
        """URL prefix for generated links; includes /p/<key> while serving a scoped project."""
        return f"{self.root_path}/p/{scope.scope_key()}" if scope.scope_key() else self.root_path

    @property
    def root_path(self) -> str:
        """URL prefix the app itself is served under, never including a project scope."""
        v = _base.base_path.strip("/")
        return f"/{v}" if v else ""

    @property
    def program_manifest(self) -> str:
        return str(_deploy_value("program_manifest") or _base.program_manifest)

    @property
    def program_manifest_repo(self) -> str:
        return _base.program_manifest_repo

    @property
    def program_manifest_path(self) -> str:
        return _base.program_manifest_path

    @property
    def program_manifest_branch(self) -> str:
        return _base.program_manifest_branch

    @property
    def hub_auth_url(self) -> str:
        return _base.hub_auth_url

    @property
    def hub_planning_public_key(self) -> str:
        return _base.hub_planning_public_key

    @property
    def program_poll_seconds(self) -> int:
        return _base.program_poll_seconds

    @property
    def program_nested_depth(self) -> int:
        return _base.program_nested_depth

    @property
    def program_sweep_seconds(self) -> int:
        return _base.program_sweep_seconds

    @property
    def webhook_secret(self) -> str:
        return _base.webhook_secret

    @property
    def auth_introspect_url(self) -> str:
        return _base.auth_introspect_url

    @property
    def host_login_url(self) -> str:
        return _base.host_login_url

    @property
    def host_home_url(self) -> str:
        return _base.host_home_url

    @property
    def trusted_origins(self) -> str:
        return _base.trusted_origins

    @property
    def embed_chrome(self) -> bool:
        return _base.embed_chrome

    @property
    def forge_repo(self) -> str:
        return _base.forge_repo

    @property
    def github_repo(self) -> str:
        return _base.forge_repo

    @property
    def git_sync_enabled(self) -> bool:
        return _base.git_sync_enabled

    @property
    def git_sync_branch(self) -> str:
        return _base.git_sync_branch

    @property
    def git_sync_remote(self) -> str:
        return _base.git_sync_remote

    @property
    def git_sync_paths(self) -> list[str]:
        return [p.strip() for p in _base.git_sync_paths.split(",") if p.strip()]

    @property
    def git_sync_poll_seconds(self) -> int:
        return _base.git_sync_poll_seconds

    @property
    def git_token(self) -> str:
        return _base.git_token


settings = _SettingsProxy()  # type: ignore[assignment]


def full(path: str) -> str:
    """Prefix a root-relative path (e.g. "/dashboard") with the configured base_path."""
    return f"{settings.base_path}{path}"
