---
name: program-strategy
description: "Use this skill when discussing project plans, receiving new requirements, after implementing new release-level functionality, or when requested to update documentation"
metadata:
  opencode/slash: "true"
---

# SKILL: Program Strategy Manager

## Purpose
Manage product roadmaps, write PRDs, prioritize features, and track releases using four plain-text markdown files as the long-term store. All product state lives in these files - no external tools required.

## Capabilities
- Generate product roadmaps from vision statements
- Write PRDs and user stories from feature descriptions
- Score and prioritize features using Value/Effort or custom frameworks
- Draft release notes and changelog entries
- Track goals and OKRs against initiatives
- Create competitive analysis summaries
- Generate capacity planning estimates
- Synthesize customer feedback into actionable feature requests

## Usage
Tell me your product vision, current backlog items, or strategic goals.
I will organize, prioritize, and document everything.

---

## Where This Skill Lives

`<skill-dir>` below means the folder containing this SKILL.md and its `scripts/`. It is found in the first of these that exists, in the project and then under the home directory: `.opencode/skills/program-strategy`, `.claude/skills/program-strategy`, `.agents/skills/program-strategy`, and `~/.config/opencode/skills/program-strategy`, `~/.claude/skills/program-strategy`, `~/.agents/skills/program-strategy`. The skill works the same in Claude Code and OpenCode; it uses only file reads, file edits and shell commands.

---

## Feature Lifecycle

All features live in PRODUCT.MD. There is no separate backlog file.

```
Idea → [Scored] → In-Progress → Live → Released
```

`Scored` is **derived, not stored** - never write it into the Status column. An Idea *displays* as Scored once it has a Value score. Effort defaults to 5 for the priority-score calculation if left blank, so a Value alone is enough to move a feature out of Ideas - Effort doesn't need to be set too. Notes have no bearing on this - a feature with a full description but no Value score still reads as Idea and stays in the Ideas column. This is computed at read time from the row's own Value/Effort - there's nothing to keep in sync, which eliminates the drift that used to happen between the stored status and the actual score data.

| Stage | Stored? | Meaning |
|-------|---------|---------|
| **Idea** | Yes | Captured idea assigned to a WBS area - raw, unstructured, or described but not yet valued |
| **Scored** | Derived | Idea with a Value score set (Effort optional - defaults to 5) - ready to start work |
| **In-Progress** | Yes | Work has started |
| **Live** | Yes | Shipped and in production; awaiting UAT sign-off |
| **Released** | Yes | Approved after UAT; final state |

**`Gap` is a flag, not a workflow stage.** A newly captured feature always starts at `Idea` (see below) - `Gap` is not something you write into a fresh feature's Status. Flagging a feature "this is a gap/concern" is a separate boolean tag (the trailing **Flag** column, see Feature table format) that can be set on a feature at *any* Status - Idea, In-Progress, even Live - independent of its workflow stage. `Gap` still exists as a legacy literal Status value (older files may have it on unscoped, pre-WBS needs); treat it exactly like `Planned` - read-compatible, never written for new features, and normalized to `Idea` for scoring/display purposes. The **Known Gaps for Team Discussion** section is the narrative complement: write a subsection for a flagged feature or for a problem that spans an entire Level 2 sub-area (e.g. `WBS 1.2`) when it doesn't map to one single feature row.

**All features require a WBS code.** When capturing a new idea, assign it to a WBS sub-area immediately. It gets a full WBS code (e.g. 1.3.4) and status `Idea`. A WBS assignment alone - even with Notes filled in - does not move a feature out of the Ideas column; only a Value score does.

**Scoring uses Value and Effort (1–10 each).** Priority score = Value ÷ Effort. Effort defaults to 5 when left blank, so you only need to set Value to prioritize a feature - this lets users assign values quickly without also having to estimate effort up front. Setting Value (with or without an explicit Effort) is what makes an Idea read as Scored. Clearing the Value reverts the display back to Idea automatically - there is no separate status to set or revert. Notes are purely descriptive and never affect the derived stage.

**Status transitions actually written to the Status column:**
- Idea (captured to WBS area) → In-Progress (work started) → Live (shipped, awaiting UAT) → Released (UAT approved)

Scored never appears as a literal transition - it's just how an Idea row currently reads based on its Value.

**Review and UAT mirror the bug lifecycle.** A `Live` feature is done but not yet accepted, exactly like a `Resolved` bug; `Released` is the accepted final state, exactly like a `Closed` bug. The feature board shows this directly:

| Board column | Status | Meaning |
|--------------|--------|---------|
| **In Progress** | `In-Progress` | Work underway |
| **Review** | `Live` | Completed, awaiting UAT sign-off |
| **Released** | `Released` | Approved after UAT |

Marking a feature Complete sets it to `Live`, so it lands in **Review** and stays there until a human approves it - independent of any changelog or release entry. Every `Live` feature is in Review; approving one advances it to `Released`. Never set `Released` yourself from a code change - that transition is the human UAT step (see below).

**When implementation work finishes, advance the feature to `Live` immediately - do not wait to be asked.** If a code change (bug fix or new functionality) satisfies an `In-Progress` (or `Idea`) feature's described requirement, update PRODUCT.MD in the same pass as the code change (in program mode, through the `strategy` CLI - see Writing Changes):
- Move its `Status` to `Live`. Never set `Released` from a code change alone - that status requires a human UAT sign-off and is a separate, later, human-triggered step.
- Rewrite the `Notes` text if it was phrased as a pending requirement (e.g. "X should do Y"). Once shipped, describe the implemented behavior instead (e.g. "X does Y"), so a `Live` row doesn't read like an open TODO.
- If the feature has no existing WBS row, don't fabricate one - ask which existing feature it belongs to, or whether it needs a new row first.

**The WBS chart is optional and on demand.** `docs/wbs.html`/`docs/wbs.png` are generated artifacts, so a PRODUCT.MD status change leaves them stale until someone regenerates them. Do not regenerate them, or suggest regenerating them, as part of a routine status, notes or score edit. Run `gen_wbs.py` (see WBS Chart Generation below) only when the user asks for the chart, or when the chart itself is what is being changed.

---

## Writing Changes: Program Mode vs. Standalone

How a status, notes, score or bug change reaches the markdown files depends on whether the project belongs to a **program**.

**Which mode applies is something you remember, not something the repository says.** A project does not record which program it belongs to. Its program is a manifest (`PROGRAM.MD`, as a path or as the URL of the repository holding it) and the project's key in it (the row whose `Repo / Path` is this repository). Keep both in your memory for this project:

- **Check memory first.** If it names this repository's manifest and key, the project is in program mode: pass `--manifest <path or URL>` and `-p <key>` on every CLI call.
- **Save them as soon as you learn them** in the normal course of work. The user names the program, you work in the program's repository or run `$S initiative` there, you see a manifest location (a `PROGRAM_MANIFEST_REPO` setting in a deployment file, a `PROGRAM.MD` beside the projects, the program's web UI), or a CLI call succeeds with them. Save the manifest location and the key, never a copy of the manifest.
- **Never ask the user** whether the project belongs to a program or where its manifest lives.
- **If memory has neither, the project is standalone** (below). Do not search for a manifest, and do not write to a planning branch by hand (a temporary worktree, a commit on `planning`): only the CLI writes to a planning branch.

**Program mode** - your memory names this repository's manifest and key. In program mode PRODUCT.MD and BUGS.MD are shared with other writers (the web UI, other developers), so **do not edit them in the working tree** - least of all on a feature branch, where the edit collides with the same row changed elsewhere. Use the `strategy` CLI instead. It applies the change to the latest copy of the file on the project's planning branch, commits it as you, and pushes it straight to the planning branch. No pull request is needed or opened for planning changes, and any pull request for the feature contains only code:

```bash
S=<skill-dir>/scripts/strategy

$S feature status 3.1.1 live            # idea | in-progress | live  (never 'released' from a code change)
$S feature status 3.1.1 released --uat-approved --summary "What users get"   # the human UAT step; records the release in ABOUT.MD (see Versioning)
$S feature status 3.1.1 released --uat-approved --headline "What changed for users"   # needed when the release is minor or major (an initiative completes, or --minor / --major)
$S feature status 3.1.1 released --uat-approved --no-changelog   # an internal change: no changelog entry, no version
$S feature notes  3.1.1 "Does X now"
$S feature score  3.1.1 8 3             # value [effort]
$S feature score  3.1.1 ""              # clear the value (and effort); "-" also clears a column
$S feature decline 3.1.1 --reason "Covered by 1.1.4"   # retire it: status Declined, score cleared, reason leads the notes; out of every progress count, row kept
$S feature decline 3.1.1 --reason "..." --headline "What changed for users"   # needed when declining the last open feature completes an initiative: records its release
$S feature reinstate 3.1.1              # undo a decline: back to Idea, unscored; the reason stays in the notes as history
$S feature add    3.1 "Feature name" --value 8 --notes "..."   # sub-area prefix; the next WBS code is assigned and printed
$S feature add    3.1 "Contract tests" --internal              # technical work users never see (see Audience)
$S feature audience 3.1.1 internal                             # or `user` (the default): who the feature is for
$S feature rename 3.1.1 "New name"      # name only; the WBS code, status, scores and every reference to the code stay
$S feature initiative 3.1.1 "Search Overhaul"            # list it under an existing initiative (this project's or the program's); additive, notes any other initiative it is in
$S feature initiative 3.1.1 "Search Overhaul" --create [--major]   # start a new project initiative: only when the user asks for one (see Initiatives are for stakeholders)
$S feature initiative 3.1.1 "Search Overhaul" --remove    # take it out again
$S feature initiative 3.1.1 "Search Overhaul" --headline "What changed for users"   # when this add or remove leaves it complete (only finished features left): records it
$S initiative complete "Search Overhaul" -p <key> --headline "What changed for users"   # record a project initiative that became complete without a release or decline
$S feature move   3.1.1 4.2             # new WBS code; initiative bullets and bug WBS refs in this project follow it
$S structure show                       # areas and sub-areas with feature counts
$S structure check                      # where Product Scope has drifted from the WBS (exit 1 if it has)
$S structure area add "Title"           # next free area number; also: area rename N "Title", area remove N
$S structure sub add 2 "Title"          # next free sub-area code in area 2; also: sub rename 2.1 "Title", sub remove 2.1
$S structure renumber 6.3 6.1           # close a gap: the sub-area, its features, and this project's initiative and bug refs follow
$S structure sub merge 1.2 --into 2.1   # retire a sub-area: all its features move to 2.1 (any area), heading removed; add --dry-run to preview, --fold-scope to keep its Product Scope text
$S structure sub move 1.6 --to-area 2     # move a sub-area, its features and its scope item under another area (new code there, e.g. 2.3; --dry-run to preview)
$S structure area merge 3 --into 1.1    # retire a whole area into one sub-area of another area
$S structure move 1.2.1 1.2.3 --into 2.1  # move chosen features to a sub-area (several at once; new codes there)
$S bug add "Short title" --severity high --notes "..." --wbs 1.2.3
$S bug status 12 resolved --fix 0.4.2   # open | investigating | resolved
$S bug close  12 --resolved-in 0.4.2    # only after UAT confirms the fix
```

- Pass `--manifest <path or repository URL>` and `-p <key>` from memory on every call. A repository URL is cloned into the CLI's cache, so no local copy of the program is needed.
- If a write fails with "cannot merge main into planning", the planning branch is stuck on a conflict with edits made on the default branch (typically standalone edits). Tell the user; with their go-ahead, `$S sync resolve -p <key>` merges anyway, keeping the planning side where the two conflict, and prints the lines it left out. Relay that list. The program Overview offers the same as a button.
- The commit author is read from `$STRATEGY_ACTOR` (`Name <email>`) or git `user.name`/`user.email`.
- The CLI needs the strategy-as-code requirements installed; if it fails with an import error, point `STRATEGY_PYTHON` at a Python that has them.
- After a CLI write the working-tree copy of the file is stale (the change lives only on the planning branch, which is never merged into the code branch). Do not re-read it as current state or "fix" it by hand; read the planning branch (`git fetch`, then `git show <branch>:PRODUCT.MD`) or the web UI.
- To remove a sub-area or area that still holds features, use `structure sub merge` / `structure area merge` (not hand-moving features one by one): features, this project's initiative bullets and bug refs, and the Product Scope item all follow in one commit. The Structure page does the same (*Merge into…*, tick-and-move, or drag onto another sub-area) and previews the new codes first. Run `--dry-run` first and relay its notes.
- `feature move` prints notes about references it cannot update (other mentions of the old code in notes or Known Gaps, and initiatives in other projects or the manifest that cite `key:old`). Relay those to the user.
- The CLI covers program initiatives (`$S initiative ...`, below) and the WBS structure (`$S structure ...`) and a feature's membership in a project initiative in ABOUT.MD (`$S feature initiative`), but not the rest of ABOUT.MD (backlog and changelog) or the prose sections (summary, users, scope summary, workflows). Edit the Product Scope text directly (it is prose) but keep it aligned with the WBS as described under PRODUCT.MD. Make those edits directly, say that you did, and expect to reconcile them with the planning branch. Never edit the `## Initiatives` section of `PROGRAM.MD` by hand; use `$S initiative`.
- User submissions wait as files under `.planning/inbox/` and are triaged with `$S inbox list`, `inbox promote <id> [--prefix 1.2]`, `inbox decline <id> --reason "..."`, `inbox duplicate <id> --of <ref>` and `inbox sweep`. Promote and decline only when the user asks you to triage; never edit those files by hand. An item of type `initiative` is a planning task from the program (see Program initiatives): `inbox promote` refuses it; resolve it with `inbox breakout` or `inbox decline`.
- Run `$S merge-driver install` once in a clone (and commit the `.gitattributes` lines it adds) so that merging branches combines PRODUCT.MD and BUGS.MD row by row, and ABOUT.MD list by list, instead of conflicting.
- Do not regenerate the WBS chart as part of these changes; `--chart` exists, but only use it when the user asks.

**Initiatives are for stakeholders.** An initiative is an outcome someone outside the team asked for or will judge, with a Goal, Success criteria and an Owner. It is what leadership and stakeholders read on the program overview, and where they propose new work, so keep the list short:

- **Never create an initiative to organise your own work.** Group internal work by WBS sub-area; that is what the structure is for. `feature initiative` refuses an unknown name, and `--create` is only for when the user asks for that initiative.
- **Do not create one to get a version bump.** Use `--minor` / `--major` on the release instead.
- **Keep about six active.** Before proposing a new initiative, suggest finishing, folding or removing an open one. When asked what to work on, favour features that close an open initiative.
- **Declare it in `PROGRAM.MD`.** The program overview lists only declared initiatives; one that exists only in a project's ABOUT.MD shows under *Show project roadmaps* (and `initiative list --local`), not in the stakeholder list.
- **When an initiative has no stakeholder,** offer to remove it: `feature initiative <code> "<name>" --remove` for each member. The features stay where they are in the WBS.

**Program initiatives.** An initiative that spans projects lives in the `## Initiatives` section of `PROGRAM.MD`. Its heading is `### Name (Major)` or `### Name (Minor)`, and `, Draft` after the size marks one that is still being planned: `### Search Overhaul (Major, Draft)`. Under the heading:

```markdown
### Search Overhaul (Major, Draft)
Goal: Customers find products in one query across web and app.
Success: p95 query under 300 ms; web and app share one index.
Ask alpha: Index API and ranking
Ask beta: Results page and filters
Aliases: Search Revamp
Not: gamma
- alpha:1.2.1
```

`Goal:` and `Success:` describe it. `Ask <project>: hint` names a project that is asked to plan its part (the hint is a note, not a feature). `Aliases:` folds another name into this initiative, `Not: <project>` keeps that project's same-named initiative separate, and `- project:WBS` lists a feature that is already a member. Initiatives with the same name in several projects' ABOUT.MD are one initiative by default, and a declared initiative takes in the same-named ones from projects. A Draft with no features shows last on the overview; once a project has features under it, it reads Planned.

Work on them with the CLI (these change the manifest, not a project; `$S initiative send` and `$S initiative list` read every member project):

```bash
$S initiative list [--all] [--local]             # declared: in progress, planned and draft; --all adds completed ones, --local adds project-only ones
$S initiative add "Search Overhaul" --major --goal "..." --success "..." --ask alpha="Index API" --ask beta
$S initiative set "Search Overhaul" --goal "..." [--minor] [--ask p=hint ...] [--clear-asks] [--publish]
$S initiative remove "Search Overhaul"
$S initiative send "Search Overhaul" [--only alpha] [--ordered]   # file each ask's planning task in that project's inbox
```

`add` creates a draft unless you pass `--publish`. On `set`, a flag you leave out is unchanged; an empty value (`--goal ""`) removes that line, and `--ask` replaces every ask. `send` skips an ask whose task is already open and sends it again if the project declined it; `--ordered` holds a project until the projects it depends on (see Depends On) have defined their part. The manifest is the repository named by `$PROGRAM_MANIFEST_REPO` when that is set (the commit is by you, pushed), else the manifest you pass with `--manifest`. Pass the repository URL: the change is committed as you and pushed. A file is written in place without history, so the CLI refuses a `PROGRAM.MD` that git tracks (a local clone of the manifest repository) and names the URL to use instead. Only the user decides to create, change, send or remove an initiative; do not do it on your own.

**A planning task in your project.** `$S inbox list -p <key>` shows a planning task as type `initiative`, titled `Plan: <name>`. Its body gives the goal, success criteria and what other projects were asked. Your part is to define requirements here, not to build anything: break it out into features in this project's WBS, which lists them under the initiative in this project's ABOUT.MD (created, with the program's Major/Minor tag, if missing), all in one commit:

```bash
$S inbox breakout <id> -p <key> --feature "1.1:Index API:8" --feature "1.2:Query planner"   # PREFIX:NAME[:VALUE]
$S inbox breakout <id> -p <key> --link 1.3.2 --link 1.3.5                                   # features the project already has
$S inbox decline  <id> -p <key> --reason "No work needed in this project"
```

Search the project's PRODUCT.MD for features that already belong to the initiative and `--link` those rather than adding duplicates; add `--feature` only for what is missing. Pick the sub-area prefix from the project's own PRODUCT.MD, and ask the user before breaking out a task whose requirements you would have to invent. A decline sends the ask back to Declined on the program overview, where it can be reworded and sent again.

**Asking about the whole program.** When the user asks about program scope (what depends on what, which initiative is blocked, how a feature in one project affects another), read the `PROGRAM.MD` manifest first: its Projects table gives each project's role and `Depends On`, and its `## Initiatives` section lists cross-project members as `project:WBS`. Then read each member project's own PRODUCT.MD from its planning branch, or use the program Overview page (`/p`) if the web UI is running. Recurse depth-first through `Depends On`, stop at a project already visited, and stay within three levels; `strategy deps <project> [--up]` does that walk for you and enforces the limits. Reading is free; change another project's files only when the user asks for that project by name, and then through that project's own `-p <key>`.

**Standalone** - your memory names no program for this repository. Edit the files directly in the working tree, as described in the sections below.

If the repository has a `planning` branch, someone may have changed these files there since your copy (another developer, the web UI). Before changing a row, read that branch's copy (`git fetch`, then `git show origin/planning:BUGS.MD`) and change only the fields you mean to change, leaving the rest of the row as it is on `planning`. When your edits reach the default branch they merge into `planning` field by field (PRODUCT.MD, BUGS.MD) and item by item (ABOUT.MD lists); rewriting a row from a stale copy would undo the other side's change. Run `$S merge-driver install` once in the clone so your own merges combine the same way.

Everything below that says "update PRODUCT.MD" or "set status" means *make that change*, by the route above.

---

## Internal Documents

### PRODUCT.MD

Stakeholder and leadership-facing product overview. The canonical registry for all features and their status.

**Section order:**

1. **Summary** - One paragraph describing what the product is and who it serves.
2. **Users** - One subsection per user persona. Each persona gets a short paragraph describing their role and what they do with the product.
3. **Product Scope** - The plain-language summary of the WBS, not a separate list. Each `###` group is a WBS **area** (the same title, in the same order as `## Features`); each bullet summarises one **sub-area** and ends with its code, `(WBS 1.2)`. Strike through + 🎆 an item only when every feature in its sub-area is Live or Released. Groups that are not WBS areas (`Out of Scope`, `Product Boundaries`) may follow the area groups. Example:
   ```
   ### Core Functionality
   - ~~IBR Ingestion Automation and Data Centralization~~ 🎆 (WBS 1.1)
   - UIUX design to enable the LCR team to manage data mappings themselves (WBS 1.2)

   ### Out of Scope
   - Owning any product's data
   ```
   Keep it aligned: whenever you add, rename or remove an area or sub-area, change the matching group or bullet in the same pass, and run `$S structure check` (it lists every place the two have drifted; fix them all).
4. **WBS Chart** - Embed the chart as a text link to the interactive HTML + a Markdown image for the PNG:
   ```markdown
   [Interactive version](docs/wbs.html)

   ![Product Work Breakdown Structure](docs/wbs.png)
   ```
   Do NOT use `<iframe>` or `<style>` tags. Git forges (GitHub, Forgejo) strip them and output their content as raw text.
5. **Core Workflows** - Numbered subsection per user persona. Each workflow is a numbered step list showing the end-to-end flow.
6. **Features** - WBS-coded tables grouped by area and sub-area. Columns: `WBS | Feature | Status | Value | Effort | Notes`, plus optional trailing `Flag | Owner | UAT Confirmed` columns. See status values and Feature table format below.
7. **Known Gaps for Team Discussion** - One subsection per gap. Written as a short paragraph explaining the problem, what's missing, and why it matters. `Gap` is a flag/tag, not a stored Status value (see Feature Lifecycle) - a subsection here doesn't require a matching `Gap`-status row, though it commonly pairs with a flagged feature (Flag column set). Reference the relevant WBS code(s) in the heading or body: a specific feature (e.g. `1.2.9`) if one exists, or an entire Level 2 sub-area (e.g. `WBS 1.2`) if the gap doesn't map to a single feature.

**WBS code format:** `{area}.{sub-area}.{feature}` (e.g. 1.1.3, 2.2.1). The first two levels are the **structure**: areas (`### 1. Title`) and sub-areas (`#### 1.1 Title`) under `## Features`. Define them in the Structure page's *Work Breakdown Structure* section or with `$S structure ...`, never by inventing a heading while adding a feature: a feature goes into an existing sub-area (`feature add` refuses an unknown one). Number areas 1..n and each area's sub-areas 1..m with no gaps; a code never changes once given, so rename and reorder freely but renumber only to close a gap (`structure renumber`).

**Feature table format:**
```markdown
| WBS | Feature | Status | Value | Effort | Notes |
| --- | ------- | ------ | ----- | ------ | ----- |
| 1.1.1 | Feature name | Idea | | | Optional notes |
| 1.1.2 | Idea with a value score set | Idea | 8 | 3 | A real description, not just a bare title |
```
The second row above displays as **Scored** in the UI and skill output, even though the Status column literally says `Idea` - see Feature Lifecycle. Value and Effort columns are optional - leave both blank on a bare, undescribed idea. Effort can also be left blank even when Value is set - it defaults to 5 for the priority score.

**Optional trailing columns** extend the same row past Notes, in this fixed order - `Flag`, `Owner`, `UAT Confirmed`, `Created At`, `Last Updated`, then `Audience`:
```markdown
| WBS | Feature | Status | Value | Effort | Notes | Flag | Owner | UAT Confirmed |
| --- | ------- | ------ | ----- | ------ | ----- | ---- | ----- | -------------- |
| 1.3.7 | Vendor Name Mapping | In-Progress | 10 | 7 | A real description |  | Ashley Murray |  |
```
You only need as many trailing columns as you're using - a row can stop right after Notes, or after Flag, or after Owner; trailing empty columns are dropped rather than kept as clutter. Add a header only for the columns actually in use across the sub-area's rows (adding the header is optional but keeps the table's column count honest for Markdown renderers - see the Closed-table rendering note under BUGS.MD).

- **Flag** - boolean gap/concern tag on the feature itself, independent of Status (see Feature Lifecycle). Literal on-disk value is `gap` when set (also accepted on read: `flagged`, `true`), blank when clear.
- **Owner** - free-text name/handle of whoever owns UAT sign-off for this feature. Optional; leave blank if unassigned. Same purpose as BUGS.MD's Owner column.
- **UAT Confirmed** - `Yes` once a human has verified a `Live` feature in production/staging - the signal that it's ready for a human to advance it to `Released`. Leave blank until then; setting it does not itself change Status. Same semantics as BUGS.MD's UAT Confirmed.
- **Created At / Last Updated** - ISO dates the tools stamp; never edit them.
- **Audience** - blank (or `user`) for a feature users will recognise, `internal` for technical work they never see: contracts, schemas, tests, infrastructure, migrations, refactors. Set it with `feature add --internal` or `feature audience <code> internal`. An internal feature is hidden from contributors (Power Users) on the Features page and its duplicate suggestions; their Bugs page hides bugs filed against it unless they reported them; its release adds no changelog entry unless it completes an initiative. It still counts toward initiative and sub-area progress. Mark the features you add for your own technical work as internal; leave user-facing the default.

**Strikethrough convention:** Use `~~text~~ 🎆` on a Product Scope item once every feature in its sub-area is Live or Released. Apply it per sub-area item, never per feature; `structure check` reports an item that is ticked too early or not yet ticked.

**Status values written to the Status column:**
- `Idea` - captured to a WBS area; not yet fully defined
- `In-Progress` - work has started
- `Live` - shipped and in production; awaiting UAT sign-off
- `Released` - UAT approved; final state
- `Planned` - legacy alias for In-Progress (backward compatible; do not use for new features)
- `Gap` - legacy alias for Idea (backward compatible; do not use for new features - flag the feature instead, via the Flag column above)

**`Scored` is never written** - it's derived from an Idea row's Value (and, optionally, Effort) at display time (see Feature Lifecycle above). If you encounter literal `Scoped` or `Scored` text in an older file's Status column, treat it as `Idea` - the app normalizes it automatically on read.

### ABOUT.MD

User-facing changelog and high-level roadmap. Should be plaintext and friendly for embedding in the application "About" page.

**Versioning scheme: MAJOR.MINOR.RELEASE, recorded when a feature is released**

The changelog is the ledger. Releasing a feature (`Released`, the human UAT step, from the CLI or the web UI) adds it to today's changelog entry in ABOUT.MD in the same commit as the status change; nobody runs a separate release step, and the apps' own repositories and workflows are not involved.

- The entry's version is computed. The base is the newest earlier entry (the first release of a project is `0.1.0`). A release is a **patch** (RELEASE + 1) unless it completes an initiative: completing a Minor initiative bumps MINOR (RELEASE back to 0), a Major one bumps MAJOR; `--minor` / `--major` ask for a higher tier for the day. The highest tier of the day wins.
- Every release on the same day lands in one entry, so releasing twenty rows is one bump. A later release the same day can raise the tier (patch to minor) and never lowers it; a new day starts a new entry from the previous version.
- An initiative bumps the version once: the entry records the initiatives it completed (`<!-- completes: Name -->`). Initiatives complete when every non-declined member is Live or Released; a member in another project (`project:1.2.3`) is not known here, so it keeps its initiative open.
- **A minor or major release must say why.** Give `--headline "..."` (the web API's `release_headline`): one or two sentences, in the words of a user of the product, about what changed for them. The command refuses without it and commits nothing. A patch needs no headline.
- Each feature is a bullet under its WBS sub-area label in the entry (`**3.1 Course views**`): `--summary "..."` is the user-facing sentence (default: the feature's name), so write it for users, not developers.
- `--no-changelog` releases a row with nothing for users (an internal change); it adds no entry and no version. An internal feature (Audience `internal`) is released this way automatically, unless it completes an initiative.
- Releasing a row that is already Released records nothing more. An open entry headed `## 0.6.0 (in progress)` keeps its version and takes the release. All product scope complete is 1.0.0.
- Do not pre-assign version numbers to initiatives or edit versions by hand; the entry is rewritten from its parts on each release the same day, so keep hand edits to the bug-fix list.

**Changelog format:** One entry per version. Group changes under their WBS sub-area label (e.g. `**1.2 Self-Service Mapping UX**`). Bug fixes get their own unlabeled section. Most recent version first.

Always place a blank line between a bold sub-area label and its list items. Python-Markdown requires this to render list items as `<li>` elements; without it, bullets appear as plain text in the About page.

**Roadmap format:**
```markdown
## Initiatives

### Search Overhaul (Major)
- {feature WBS code}

### Bug Bash (Minor)
- {feature WBS code}

## Backlog
- Items outside current product scope
```

Each `### ` heading under `## Initiatives` names one initiative and tags it
`(Major)` or `(Minor)`. Its body lists the WBS codes of member features - not
sub-area labels; an Initiative groups individual features regardless of
which sub-area they belong to. An Initiative completes once every listed
feature reaches Live/Released. Add one here only for a stakeholder outcome
(see Initiatives are for stakeholders), and declare it in `PROGRAM.MD`.

### README.MD

Operational and development details including technical architecture, local setup, configuration reference, database migrations, testing, build/deploy, and authentication modes.

### BUGS.MD

Bug tracking. Two sections: `## Active` (bugs still on the board, including code-fixed ones awaiting UAT) and `## Closed` (bugs fully done and verified).

**Active table format:**
```markdown
## Active

| ID | Title | Severity | Status | Notes | WBS | Fix Version | Owner | UAT Confirmed | Issue |
|----|-------|----------|--------|-------|-----|-------------|-------|----------------|----------|
| 1 | Short title | Medium | Open | Optional notes | 1.2.3 |  |  |  |  |
```

**Severity values:** `Critical`, `High`, `Medium`, `Low`

**Status values:** `Open`, `Investigating`, `Resolved`

**Bug status lifecycle:**
- `Open` → `Investigating` (root cause being identified)
- `Investigating` → `Resolved` (code-level fix has landed, but not yet verified in UAT)
- `Resolved` → `Closed` (fix verified - user confirms or tests pass in production; the bug moves to the `## Closed` section)
- `Resolved` → `Investigating` (UAT fails or the fix doesn't hold - the bug panel's "Mark Incomplete" button reopens it and clears the resolution metadata that no longer applies, Fix Version and UAT confirmation)

`Open`, `Investigating`, and `Resolved` are all *active* - a bug keeps its board row and, when mirrored, its forge issue stays open through all three. Only moving to `## Closed` closes the mirrored issue. This matches the forge's issue flow: `Open → Open → Open → Closed`.

**When a fix is implemented but not yet verified by the user or in production, set status to `Resolved`** (in program mode: `strategy bug status <id> resolved --fix <version>`). Do not close the bug (move it to `## Closed`) until the fix is confirmed in UAT.

**Fix Version** is the planned build version in which the fix will ship (e.g. `0.2.2`). Set it when advancing a bug to `Resolved`. Leave blank for `Open` and `Investigating` bugs. The UI displays it as a badge on Resolved cards.

**Owner** is a free-text name/handle of whoever is working the bug. Optional; leave blank if unassigned.

**UAT Confirmed** is `Yes` once a human has verified the fix in production/staging - it's the signal that a `Resolved` bug is ready to advance to `Closed`. Leave blank until then; any value other than `Yes`/`true` reads as unconfirmed.

**Issue** (headed `GH Issue` in older files, which read the same and keep their header) is a one-way mirror column - never hand-edit it. A background reconciliation loop creates a real issue on the project's git forge (GitHub or Forgejo) for any bug row that doesn't have one yet, writes the issue number back into this column, and keeps the issue's open/closed state in sync with which section the row lives in (`## Active` → open, `## Closed` → closed). Each mirrored issue's body embeds an invisible `<!-- strategy-as-code:bugs-md-id=N -->` marker so re-scans stay idempotent even if this column's value is ever lost (e.g. a deploy that restores BUGS.MD from a stale commit and reverts the column to blank - this has happened in practice). If a bug's Notes mention a screenshot being attached, the same loop looks for `.screenshots/bug_<ID>.*` in the project directory and uploads it as a release asset on the forge, linked from the mirrored issue.

**Closed table format:**
```markdown
## Closed

| ID | Title | Notes | Resolved In | Issue |
|----|-------|-------|-------------|----------|
| 3 | Short title | web/routes.py — root-caused and fixed | 0.2.0 |  |
```

When closing a bug, its row is removed from `## Active` and a new row is appended to `## Closed` carrying forward the bug's own Notes (its Fix Version becomes Resolved In; its Issue number, if any, also carries over). There is no Date column - `close_bug`/`transform_close_bug` take no date argument. `Fix In Progress` on an old row still reads as `Resolved` (a retired status folded into the current lifecycle), and a legacy `## Resolved` header is still read as `## Closed` so old files keep working - but rename a legacy `## Resolved` header to `## Closed` the next time you touch that file, rather than perpetuating the old name.

Avoid literal `|` characters anywhere in a bug's Title or Notes, even markdown-escaped (`\|`) - the parser splits table rows on raw `|` with no regard for escaping, so any literal pipe (escaped or not) shifts every field after it by one column. Use a word instead (e.g. "or") wherever a pipe would otherwise be tempting.

The `WBS` column in Active is optional; leave blank if the bug has no feature association.

IDs are auto-assigned integers starting at 1. Do not reuse IDs.


---

## WBS Chart Generation

The chart generator script ships with the skill. Find it in order:

`<skill-dir>/scripts/gen_wbs.py` (see Where This Skill Lives for `<skill-dir>`)

Run it from the project root:
```bash
python <skill-dir>/scripts/gen_wbs.py
```

Outputs:
- `docs/wbs.png` - static PNG (150 DPI, 30×12 in)
- `docs/wbs.html` - self-contained interactive HTML with hover effects

### Updating the chart

PRODUCT.MD is the single source of truth. The script parses the `## Features` section directly - no separate data structure to maintain. Regenerate only when asked; a stale chart is expected between regenerations, and is not something to flag or offer to fix after ordinary edits.

The parser reads:
- `### N. Title` → swimlane (Level 1 area)
- `#### N.N Title` → section (Level 2 sub-area)
- `| WBS | Feature | Status |` table rows → features (Level 3)

Status values in PRODUCT.MD: `Idea`, `In-Progress`, `Live`, `Released`, `Planned` (legacy). Legacy `Gap`/`Scoped`/`Scored` text from older files is normalized to `Idea`. The chart only distinguishes done (`Live`/`Released`, shown struck through) from everything else - it doesn't need the Scoped/Scored derivation, since Idea/In-Progress/Planned are all "not done" either way.

### Chart design notes

- Swimlane layout: one horizontal lane per Level 1 area
- Level 2 section widths are proportional to feature count, with minimum width enforced so short headers never clip (`distribute_widths()`)
- Section headers use a red-to-blue heatmap (0% complete = red, 100% = blue) via `LinearSegmentedColormap`
- Level 3 features are listed as text inside the section body; Live features render with strikethrough and muted color
- HTML version uses `flex` proportional widths and `column-count: 2` for sections with more than 9 features
- PNG dimensions: 22×12 in at 150 DPI; HTML capped at `max-width: 960px`

---

## Running the UI

When asked to open, run, start, or launch the planning dashboard (also "strategy-as-code UI"), find the skill's launcher script and run it in the background with `PROJECT_DIR` set to the current working directory. A bare "run the UI" is ambiguous when the project has its own application: ask which one is meant before starting anything.

**Locate the script** - `<skill-dir>/scripts/run-ui.sh` (see Where This Skill Lives for `<skill-dir>`).

**Run it:**
```bash
PROJECT_DIR=$(pwd) bash /path/to/run-ui.sh &
```

After starting, open the browser:
```bash
open http://localhost:8765      # xdg-open on Linux
```

If the port is already in use, set `PORT` to a different value and pass it through:
```bash
PORT=8766 PROJECT_DIR=$(pwd) bash /path/to/run-ui.sh &
open http://localhost:8766      # xdg-open on Linux
```

The UI reads the markdown files from `PROJECT_DIR` on each page load - no restart needed after editing files.

---

## External Documents

Generate on-demand when needed. If they lack details, capture those details in the internal documentation first:
Roadmap tables, PRD docs, Gantt-style timelines, OKR trackers, sprint plans

## Integrations

Works with forge issues (GitHub, Forgejo), Linear, Notion, Jira via paste-in context
