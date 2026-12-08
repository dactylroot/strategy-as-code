"""Unblock a planning branch that cannot take the default branch's changes.

`Project.sync` merges the default branch into the planning branch, and the
field-level driver combines most edits. What it cannot combine (the same prose
line changed on both sides, say) stops every read and write of the project.
`keep_planning` makes that merge anyway: where the two sides conflict, the
planning branch's lines win, everything else from the default branch comes in,
and the incoming lines left out are listed in the result and the commit message.
They are not lost: they stay in the default branch's history.
"""
from __future__ import annotations
from dataclasses import dataclass, field

from . import pullrequest
from .mergedriver import kind_of, merge_text
from .registry import GitError, Registry, RegistryError
from .writer import DEFAULT_COMMITTER, Actor, WriteConflict, _REJECTED, _commit_env


@dataclass
class Resolution:
    project: str
    merged: bool                      # False when there was nothing to resolve
    sha: str = ""
    files: list[str] = field(default_factory=list)
    dropped: dict[str, list[str]] = field(default_factory=dict)   # file -> incoming lines left out

    def as_dict(self) -> dict:
        return {"project": self.project, "merged": self.merged, "sha": self.sha,
                "files": self.files, "dropped": self.dropped}


def _message(base: str, target: str, dropped: dict[str, list[str]]) -> str:
    lines = [f"Merge {base} into {target}, keeping {target} where they conflict", ""]
    if not dropped:
        lines.append("No line was left out.")
    for path, lost in dropped.items():
        lines.append(f"Left out of {path} (still in {base}'s history):")
        lines += [f"  {line}" for line in lost]
    return "\n".join(lines)


def keep_planning(registry: Registry, key: str, actor: Actor | None = None,
                  committer: Actor = DEFAULT_COMMITTER) -> Resolution:
    project = registry.ensure_clone(key)
    with project.locked():
        project.git("fetch", "--prune", "origin")
        base = project.default_branch()
        target = project.target_branch
        if not target or target == base:
            raise RegistryError(f"{key} writes to {base} directly; there is no planning branch to unblock")
        if not project._remote_has(target):
            raise RegistryError(f"{key}: {target} does not exist on the remote yet")
        project.git("checkout", "-q", "-B", target, f"origin/{target}")
        project.git("reset", "-q", "--hard", f"origin/{target}")
        project.git("clean", "-qfd")
        try:
            project.git("merge", "--no-edit", "--no-commit", "-q", f"origin/{base}")
            clean = True
        except GitError:
            clean = False
        if clean:
            project.git("merge", "--abort", check=False)
            project.git("reset", "-q", "--hard", f"origin/{target}")
            project.status.conflict_files = []
            return Resolution(key, merged=False, sha=project.git("rev-parse", "HEAD"))

        files = project.git("diff", "--name-only", "--diff-filter=U").splitlines()
        dropped: dict[str, list[str]] = {}
        try:
            for path in files:
                stage = {n: project.git("show", f":{n}:{path}", check=False) for n in (1, 2, 3)}
                if not stage[2] or not stage[3]:
                    raise RegistryError(f"{key}: {path} was deleted on one side; resolve it in git by hand")
                lost: list[str] = []
                text = merge_text(stage[1], stage[2], stage[3], kind_of(path), dropped=lost)
                (project.path / path).write_text(text + ("\n" if not text.endswith("\n") else ""), encoding="utf-8")
                project.git("add", "--", path)
                if lost:
                    dropped[path] = lost
            project.git("commit", "-q", "-m", _message(base, target, dropped), env=_commit_env(actor, committer))
            sha = project.git("rev-parse", "HEAD")
            try:
                project.git("push", "origin", f"{target}:{target}")
            except GitError as exc:
                if any(token in exc.stderr for token in _REJECTED):
                    raise WriteConflict(f"{key}: {target} moved while resolving; try again") from exc
                raise
        except Exception:
            project.git("merge", "--abort", check=False)
            project.git("reset", "-q", "--hard", f"origin/{target}")
            raise
        project.status.conflict_files = []
        project.status.last_ok = True
        project.status.last_error = None
        project.status.sha = sha
        pullrequest.request_sync(project, base)
        return Resolution(key, merged=True, sha=sha, files=files, dropped=dropped)
