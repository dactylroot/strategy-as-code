"""What the real hub answers, for the fake hubs in these tests: the capabilities of each Project Planning role
(hub: app/planning_caps.py). Project Planning enforces the capabilities and never the role name."""

CAPABILITIES = {
    "viewer": ("planning.read",),
    "editor": ("planning.read", "planning.write"),
    "admin": ("planning.read", "planning.write", "planning.manage"),
    "contributor": ("features.read", "bugs.read.limited", "about.read", "inbox.read.own", "inbox.submit",
                    "inbox.submit.feature", "inbox.edit.own"),
    "reporter": ("about.read", "inbox.read.own", "inbox.submit"),
}


def caps_for(role: str) -> frozenset:
    return frozenset(CAPABILITIES.get(role, ()))


def caps_header(role: str) -> str:
    return ",".join(sorted(caps_for(role)))
