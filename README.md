# strategy-as-code

Core information for communication, design, and project planning.

Each interface audience is supported by a respective markdown file.

Other workflows and reports for stakeholders, engineers, and end-users derive from these sources of truth.

Interface with: 

| File         | Purpose                                   | Audience                      | Interface                        |
| ------       | ---------                                 | ----------                    | -----------                      |
| `PRODUCT.MD` | Overview, WBS structure, feature registry | Stakeholders                  | Web UI                           |
| `README.MD`  | Operational and dev documentation         | Operational and dev engineers | Claude skill & Markdown          |
| `ABOUT.MD`   | Changelog and roadmap                     | Users                         | Markdown for app & documentation |
| `BUGS.MD`    | Bug tracking and triage                   | All                           | Markdown & Web UI                |

## Screenshots

The UI defaults to light mode with a theme toggle in the header.

**Overview** - lifecycle pipeline, flagged gaps, and WBS completion

![Overview](sample-project/screenshots/dashboard.png)

**Features** - searchable explorer, WBS structure, and a five-column board from Ideas to Released

![Features](sample-project/screenshots/features.png)

**Roadmap** - Backlog, named Major/Minor Initiatives, and Next Release

![Roadmap](sample-project/screenshots/roadmap.png)

**Bugs** - Open, Investigating, and Resolved board with Closed history

![Bugs](sample-project/screenshots/bugs.png)

**Program overview** - several projects in one view with shared initiatives, blocked work, and bug counts. Run it from `sample-program/` with `PROGRAM_MANIFEST=sample-program/PROGRAM.MD`

![Program overview](sample-program/screenshots/overview.png)

The overview lists in-progress and planned initiatives (completed ones sit behind "Show completed"). Initiatives with the same name in several projects' `ABOUT.MD` roadmaps, and in `PROGRAM.MD`, are shown as one. Two optional lines under an initiative in `PROGRAM.MD` change that:

```markdown
### Faster Checkout (Major)
Aliases: One-Tap Pay     <!-- another name that means this initiative -->
Not: storefront          <!-- storefront's own "Faster Checkout" is a different initiative -->
- platform:1.2.1
```

## Ways to deploy

The same app runs four ways. Pick the one that fits how your team works.

| Method | Best for | How it runs | Details |
| ------ | -------- | ----------- | ------- |
| **Ad-hoc via AI skill** | A developer or PM who wants a quick look at the current project | Ask Claude to "open the planning dashboard" from any session. It starts a local server on the current directory | [Install the Claude skill](#install-the-claude-skill) |
| **Standalone** | A shared service for stakeholders who do not have repo access | Its own domain and port with local login, run from Python, Docker, or the pre-built ghcr.io image | [Run the UI](#run-the-ui) and [Standalone](#standalone) |
| **Program** | Several projects planned together under one UI | One `PROGRAM.MD` manifest lists the member projects. Each is served under `/p/<key>/` with a program overview on the front page | [Environment variables](#environment-variables) (`PROGRAM_MANIFEST`) |
| **Embedded** | A product that wants planning pages inside its own app | Served under a path prefix of the host app, trusting the host's session and optionally hiding its own nav | [Embedded](#embedded) |

Standalone and embedded deployments can also be [locked](#locked) to a single project directory.

## Install the Claude skill

The `program-strategy` skill teaches Claude Code to manage your product documentation using the four-file format above. It covers:

- Capturing ideas to a WBS area and scoring them by Value and Effort
- Moving features through Idea, In-Progress, Live, and Released
- Grouping features into Major/Minor Initiatives; completing one makes a minor or major release
- Tracking bugs from Open through Resolved to Closed
- Drafting changelog entries and regenerating the WBS chart

**Global install** (available in all projects):

```bash
git clone https://github.com/dactylroot/strategy-as-code
cd strategy-as-code
./scripts/install-skill.sh
```

**Per-project install** (available only in one project):

```bash
./scripts/install-skill.sh /path/to/your/project
```

The script symlinks `.claude/skills/program-strategy/` into the target skill directory. Once installed, open any Claude Code session in the target project and invoke it with:

```
/program-strategy
```

The skill manages the four markdown files directly - reading and editing them in whichever directory the Claude Code session is open in.

**OpenCode:** it reads `.claude/skills/` and `~/.claude/skills/` too, so the install above works unchanged. To install under OpenCode's own directories instead, pass `--opencode` (global: `~/.config/opencode/skills/`, per-project: `.opencode/skills/`):

```bash
./scripts/install-skill.sh --opencode [/path/to/your/project]
```

To launch the planning dashboard from within a skill session, tell Claude:

```
open the planning dashboard
```

Claude will start the server pointed at the current project directory and open `http://localhost:8765` in your browser. The UI reads files on each page load, so edits the skill makes are visible immediately without restarting. If the port is taken, Claude can start it on another one with `PORT`.

## Run the UI

### Local (Python)

Requires Python 3.12 and [pyenv](https://github.com/pyenv/pyenv).

```bash
pip install -r requirements.txt
PROJECT_DIR=/path/to/your/project ./run.sh
```

Runs on `http://localhost:8765` with auto-reload. Set `APP_TITLE` to override the page title or `PORT` to change the port:

```bash
APP_TITLE="My Product" PORT=8766 PROJECT_DIR=/path/to/your/project ./run.sh
```

The UI reads the markdown files on each page load. Changes made in the UI (scoring, status moves, roadmap edits, bug triage) are written back to those same files.

### Docker

Copy `.env.example` to `.env` and set your project path:

```bash
cp .env.example .env
# Edit .env: PROJECT_SOURCE_PATH=/path/to/your/project
```

Then start the container:

```bash
docker-compose up
```

Runs on `http://localhost:8765`.

### Pre-built image (ghcr.io)

```bash
docker run -p 8765:8000 \
  -v /path/to/your/project:/project \
  ghcr.io/dactylroot/strategy-as-code:latest
```

Supports `linux/amd64` and `linux/arm64`.

#### Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PROJECT_DIR` | `/project` | Path to project inside the container |
| `APP_TITLE` | Derived from `PRODUCT.MD` | UI page title |
| `PORT` | `8000` | Port to bind |
| `GIT_REPO_URL` | | Git repo to clone on first run |
| `GIT_TOKEN` | | HTTPS token for push/sync, and the forge API token for pull requests and the bug-to-issue mirror |
| `GIT_USERNAME` | `x-access-token` | User name sent with `GIT_TOKEN` over HTTPS. GitHub's default works for a GitHub token; give a Forgejo account name for Forgejo |
| `FORGE_KIND` | `github` | The git forge the planning repositories live on: `github` or `forgejo` (Gitea API). One forge per deployment - see [Forges](#forges) |
| `FORGE_URL` | `https://github.com` | The forge's web address. Required for `forgejo`, e.g. `https://forge.example.com` |
| `FORGE_API_URL` | GitHub: `https://api.github.com`; Forgejo: `<FORGE_URL>/api/v1` | The REST API root, when it is not the default |
| `FORGE_REPO` | (empty) | `owner/repo` that receives the bug-to-issue mirror; its presence enables the mirror. `GITHUB_REPO` still works |
| `FORGE_UPLOADS_URL` | `https://uploads.github.com` | GitHub's release-asset upload host (unused by Forgejo) |
| `FORGE_HOSTS` | (empty) | Extra host names or ssh aliases that mean the forge in a repository URL, comma separated (git also gets the credential for each as `https://<host>`) |
| `FORGE_TLS_VERIFY` | `true` | `true`, `false`, or the path of a CA bundle - for the API calls and for git itself. A forge with a private CA needs the bundle |
| `GIT_USER_NAME` | | Git commit author name |
| `GIT_USER_EMAIL` | | Git commit author email |
| `AUTH_CONFIG` | `~/.config/strategy-as-code/auth.yml` | Path to local-login config (`enabled`, `username`, `password`, `secret_key`) |
| `SERVER_CONFIG` | `~/.config/strategy-as-code/server.yml` | Path to deployment config (`project_dir`, `lock_project`, `app_title`) |
| `BASE_PATH` | (empty) | URL prefix to serve under, e.g. `/strategy` - see [Embedded](#embedded) below |
| `AUTH_INTROSPECT_URL` | (empty) | Host session-introspection endpoint - see [Embedded](#embedded) below |
| `HUB_PLANNING_PUBLIC_KEY` | (empty) | The hub's token signing key (base64url Ed25519, from the hub's `GET /internal/planning-key`). Enables `X-Planning-Token`: an app's server shows a person this project's Features and Bugs pages with a token the hub signed, so the person needs no access here; see Roles in hub mode |
| `HUB_AUTH_URL` | (empty) | RevOps hub `/internal/auth?app=strategy`. Enables hub identity: the visitor's cookie is forwarded, the hub's `X-User-Email` and `X-Capabilities` answer is the only identity accepted (the hub decides who holds what; this app enforces capabilities and never interprets a role name, see Roles in hub mode; the request names its project with `&project=<key>` and the manifest key must equal the hub's app key), and `X-Host-User` is ignored |
| `PROGRAM_MANIFEST` | (empty) | Path to a `PROGRAM.MD`. Enables program mode: each project listed in its Projects table is cloned and served under `<base>/p/<key>/`, and the front page becomes the program overview. Can also be set as `program_manifest` in `server.yml` |
| `PROGRAM_MANIFEST_REPO` | (empty) | Git URL of a repository holding `PROGRAM.MD`, as an alternative to `PROGRAM_MANIFEST`. The service clones it (with `GIT_TOKEN`), reloads the project list from it on every poll and on a push webhook for it, and commits changes to the manifest's `## Initiatives` section to it as the signed-in person. The Projects table is never written by the service. Startup fails if the manifest cannot be fetched |
| `PROGRAM_MANIFEST_PATH` | `PROGRAM.MD` | Path of the manifest inside `PROGRAM_MANIFEST_REPO` |
| `PROGRAM_MANIFEST_BRANCH` | (empty) | Branch of `PROGRAM_MANIFEST_REPO` to read and write; empty = its default branch |
| `PROGRAM_POLL_SECONDS` | `45` | Background refresh of every member project's clone; `0` turns it off |
| `PROGRAM_NESTED_DEPTH` | `3` | A manifest row with `Kind` = `program` is a nested program: its own `PROGRAM.MD` (in its `Planning Dir`) is read and its projects are listed as `<row key>.<project key>`, with their `Depends On` prefixed the same way. This is how many levels to follow; `0` turns nesting off. A program that would contain itself (same repository and folder further up) is always refused. Re-read on every poll |
| `PROGRAM_SWEEP_SECONDS` | `86400` | How often every project's inbox is swept: items untriaged for 60 days move to `.planning/inbox/archive/`, one commit per project that had any; `0` turns it off |
| `PLANNING_PR` | `true` | After a push to a branch-mode project's planning branch, open (or refresh the description of) one pull request to the default branch. Needs `GIT_TOKEN` and a repository on the configured forge; `false` turns it off. `strategy pr -p <key>` does the same on demand |
| `WEBHOOK_SECRET` | (empty) | Enables `POST <base>/hooks/refresh` for signed push events (GitHub's `X-Hub-Signature-256`; Forgejo's `X-Forgejo-Signature` or `X-Gitea-Signature`) |
| `HOST_LOGIN_URL` | (empty) | Host's login page, used as the redirect target in embedded mode |
| `HOST_HOME_URL` | (empty) | Host's home page; the Program overview title links to it, and the no-access page when no project applies |
| `EMBED_CHROME` | `false` | When `true`, hides this app's own sidebar/nav - use when the host page already provides navigation, e.g. inside an iframe |

### Forges

Everything beyond plain git that touches the repository host goes through `app/forge.py`, so the same service runs on GitHub or on Forgejo:
the `strategy pr` command and the pull request opened after a planning push, the bug-to-issue mirror (issues, severity labels, closing, screenshot
assets), the credential git itself presents, and the push webhook's signature. GitHub is the default and needs no setting. For Forgejo:

```
FORGE_KIND=forgejo
FORGE_URL=https://forge.example.com
GIT_TOKEN=<an access token with repository read/write and issue write>
GIT_USERNAME=<the token's Forgejo account>
FORGE_TLS_VERIFY=/etc/ssl/forge-ca.pem     # only for a private CA
```

Where the two differ, the code follows the forge: Forgejo takes label ids rather than names (the severity labels are created on first use), has no
head or base filter on its pull request list (the open ones are paged and matched by branch), caps a page below what is asked (so only an empty page
ends a listing), uploads assets as a multipart form to the API host, and has no close reason. The `Issue` column in `BUGS.MD` holds the mirrored issue number
whichever forge holds the issue; files headed `GH Issue` read the same, and the header is left as it is. A deployment serves one forge: every project in its manifest must live on it, listed by its https URL (the service
authenticates with `GIT_TOKEN` over https; a bare ssh alias such as `forge:owner/repo.git` would be read as a local path).

### Roles in hub mode

The hub owns the roles: what a role means is a set of capabilities in the hub's `app/planning_caps.py`, sent in `X-Capabilities`. The role names below are the hub's labels; this app checks capabilities only (`planning.read`, `planning.write` and `planning.manage` for the first two rows, and the limited ones listed under each route in `LIMITED_ROUTES`).

| Role | Who the hub gives it to | What it reaches |
|---|---|---|
| `viewer` | (reserved) | Every page, read only |
| `editor`, `admin` | Hub administrators | Everything, in every project |
| `contributor` | An active Power User of the project's app | In its own project only: the Features and Bugs pages (a read-only view with a submit form, not the editing pages), `POST /api/inbox` for bugs and features, `GET /api/inbox/mine`, `PATCH` and `DELETE` on its own waiting items, screenshots of its own items, and `GET /api/about/html` |
| `reporter` | Anyone else with a grant in the project's app | In its own project only: `POST /api/inbox` for bugs, `GET /api/inbox/mine`, screenshots of its own items, and `GET /api/about/html`. No page opens |

A limited person is held to a table of capability, method and path patterns (`LIMITED_ROUTES` in `app/hub_identity.py`): a route not listed there is closed to them, so a new endpoint stays closed until someone lists it. Ownership of an inbox item is checked by the endpoint, by the submitter's email.

What a contributor sees is filtered on the server (`app/contributor.py`): every feature, with its notes; a bug only when it has a WBS reference or the contributor submitted it, with its notes only when it is theirs; a closed bug only when it is theirs (the Closed table has no WBS column).

### Tokens for an app's server

A request with `X-Planning-Token` is answered from the token and the hub is not asked (`app/planning_token.py`). The hub signs it with Ed25519 for one person and one project, for two minutes. It must be for the project in the path, only its limited capabilities are honoured (an app can never make a person an editor), `vo` (view only) refuses every write, and paths outside `/p/<project>/` are refused. `GET /api/limited/features` and `GET /api/limited/bugs` are the contributor pages as data, with the same bug visibility, for an app that renders them itself. The token is not single use: an app may send one for several requests while it lasts.

### Writes must come from this site's own pages

In hub mode the API router refuses a write (any method but GET, HEAD or OPTIONS) that the browser says came from elsewhere (`refuse_cross_site_writes` in `app/hub_identity.py`, a dependency of the API router, so every present and future `/api` write is covered). `Sec-Fetch-Site` of `same-origin` or `none` is accepted; `cross-site` and `same-site` get a 403, which is what stops a page on another host under the same site from using a visitor's hub cookie (`SameSite=Lax` alone does not). A browser that sends no `Sec-Fetch-Site` is judged by `Origin`, which must be the server's own origin or that of `HOST_HOME_URL` (the Renewals proxy hides the public host from this server). A request with neither header is not a browser and is let through. Standalone and embedded modes are unchanged.

### Submissions and their outcomes

A bug does not wait: `POST /api/inbox` with `type: bug` adds the row to BUGS.MD as Open, owned by the submitter, in the same commit, and keeps only the triaged record `.planning/triaged/<id>.md` (`promoted`, `bug N`) so the submitter's app can still find it; the screenshot posted afterwards to `/api/inbox/<id>/screenshot` attaches to that bug. A feature request is one file under `.planning/inbox/`, committed as the submitter. Its id ends with a tag of the submitter's email (`submitter_tag`), so an app can find one person's items by file name. Until it is triaged only its submitter changes it. Promoting, declining or marking a duplicate moves it, without its description or screenshot, to `.planning/triaged/<id>.md` with the outcome (`promoted` with what it became, `declined` with the reason, `duplicate` of what), kept for a year. A screenshot is not committed to the project: files under `.planning/inbox/` and `.planning/screenshots/` are excluded in the clone and kept on `refs/planning/assets`, a single parentless commit holding only the screenshots that exist now. It is outside `refs/heads`, so a default clone does not fetch it, and removing a screenshot (decline, withdraw, bug closed) force-pushes a new commit without it. `GET /api/inbox/mine` returns a person's waiting and triaged items, each promoted one with the current state of the row that carries its `(inbox <id>)` marker.

**Drafting program initiatives.** Creating, changing, removing and sending them is limited to hub admins (editors and viewers can read the list); without hub identity the program endpoints are open as before. An initiative tagged `(Major, Draft)` in `PROGRAM.MD` is being planned. `Goal:` and `Success:` describe it, and one `Ask <project>: hint` line per project names who is asked to plan their part (a hint, not a feature):

```markdown
### Search Overhaul (Major, Draft)
Owner: sean.nilsen@trace3.com
Created: 2026-12-03
Goal: Customers find products in one query across web and app.
Success: One query returns products and help articles in under 300 ms.
Ask platform: Search index API
Ask storefront: Results page
```

`Owner:` and `Created:` record the author the way features and bugs do: creating an initiative from the UI, API or `strategy initiative add` stamps the signed-in email and today's date. The date is written once and never changes; `PATCH` with `owner` (or `strategy initiative set --owner`) hands the initiative to someone else. `scripts/backfill_initiative_authors.py <manifest clone>` fills in older initiatives from the commit that added them (a report unless `--write`; bot commits are skipped).

**Searching the program.** The Program overview has one search box and a Submitted by selector. A search covers initiatives (name, aliases, goal, success, author, and the name, notes and owner of every member feature), features outside any initiative, open bugs (Open and Investigating; Resolved and closed bugs are not searched) and items waiting in each project's inbox. Every word must match, and the owner is the feature owner, bug owner, inbox submitter or initiative author. `?q=` and `owner=` in the page address share a search. `GET /api/program/search?q=&owner=` returns `{initiatives, records}`, `GET /api/program/initiatives` accepts the same `q` and `owner`, and `strategy initiative search "words" --owner email` prints the matches.

Program-level endpoints (hub administrators; they write the manifest, which needs `PROGRAM_MANIFEST_REPO` to be versioned): `GET /api/program/initiatives?status=draft,planned,in progress,complete` (default: all but Complete), `POST /api/program/initiatives`, `PATCH` and `DELETE /api/program/initiatives/<name>` (`draft: false` publishes a draft; the name cannot change), and `POST /api/program/initiatives/<name>/send` (`projects`, `ordered`). Sending writes one inbox item of type `initiative` into each asked project, a snapshot of the goal, success criteria and what the other projects were asked; `ordered` holds an ask until the projects it depends on have defined theirs. A project resolves its task with `POST /p/<key>/api/inbox/<id>/breakout` (`features: [{prefix, name, value, notes}]`), which adds the features, lists them under an initiative of the same name in its ABOUT.MD (tagged Major or Minor as the program says) and records the task as done, in one commit; or declines it with a reason. Each ask reads as Drafted, Sent, Breaking out, Defined or Declined, derived from the project's inbox and roadmap. An initiative with a task still open is not Complete, and one with no features yet is a Draft rather than in progress.

**View As.** In hub mode a request with `X-View-As: <email>` from a hub administrator is answered as that person: the hub is asked `?as=` and returns their role for the project and marks it view only (`X-View-Only: 1`). The pages and routes are the viewed role's (a reporter opens none, a contributor only Features and Bugs), and every request that would change anything is refused with 403. Anyone who is not a hub administrator, a person with no role in the project, and a hub that does not mark the answer view only are all refused, so a viewed session is never taken for a real one. Funnel's View as sends the header from the shared About page.

`GET /api/about/html` is the project's ABOUT.MD rendered, with its newest released version; the apps show it on their About page.

### Deployment modes

The app runs in one of three modes, chosen by which of the variables above are set.

#### Standalone

The default. The app owns its own domain/port and handles its own login against `auth.yml`.

```bash
PROJECT_DIR=/path/to/your/project ./run.sh
```

#### Locked

Pins the UI to a single project directory and hides the "Switch Project" screen. Combine with either standalone or embedded mode. Set `lock_project: true` in `server.yml` (path from `SERVER_CONFIG`):

```yaml
project_dir: /path/to/your/project
lock_project: true
```

#### Embedded

Serves the app inline under a host project's own domain at a path prefix, trusting the host's session instead of showing a second login screen.

```bash
BASE_PATH=/strategy \
AUTH_INTROSPECT_URL=http://host-app:8080/internal/whoami \
HOST_LOGIN_URL=/login \
EMBED_CHROME=true \
PROJECT_DIR=/path/to/your/project ./run.sh
```

- `BASE_PATH` prefixes every route, redirect, and link so the app resolves correctly behind a reverse proxy forwarding `host.com/strategy/*` to it.
- `AUTH_INTROSPECT_URL` points at an endpoint on the host that validates its own session cookie, however the host authenticates its users (Okta or otherwise), and returns `200` or `401`. Setting this replaces local login entirely, and access fails closed if the host is unreachable.
- `HOST_LOGIN_URL` is where unauthenticated visitors get redirected, so there's exactly one login screen for the combined experience.
- `EMBED_CHROME=true` hides this app's own sidebar/nav, e.g. when it's shown inside an iframe on a host page that already has its own navigation. The host is then responsible for letting users get to Overview/Features/Roadmap/Structure/Bugs (e.g. by pointing the iframe's `src` at `{BASE_PATH}/dashboard`, `{BASE_PATH}/features`, etc). The host can also pass `?theme=light` to skip the dark-mode flash on load.

To attribute bugs/features created through the embed to the actual host user (not a shared service account), have the host's reverse proxy forward an `X-Host-User` header (any stable identifier - username, email) on every request it proxies through. `POST /api/bugs` and `POST /api/features` use it as the `owner` when the request body doesn't set one explicitly; owner and UAT-confirmed can be reassigned later from either app's UI regardless of how they were first set.
