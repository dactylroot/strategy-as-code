"""A Project Planning token the hub signed for an app's server (hub: app/planning_caps.py).

Funnel or Renewals shows a person this project's Features and Bugs pages from its own server. The app authenticates the
person, asks the hub for a token with its own signed call, and forwards it as `X-Planning-Token`. Nothing here trusts
the app: the hub's Ed25519 signature is the only trust anchor (`hub_planning_public_key`, the key the hub publishes at
/internal/planning-key), so the app can neither widen what a person may do nor ask about another project.

    token  = "v1." + b64url(claims JSON) + "." + b64url(Ed25519 signature over "v1." + b64url(claims))
    claims = {iss, aud, sub: email, project, caps, vo: view only, iat, exp, jti}

The token is for one project, and it expires within minutes. It is not single use: an app may send one for several
requests while it lasts, so a replay inside that window is possible and adds nothing the person could not already do.
"""
from __future__ import annotations
import base64
import binascii
import json
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .config import settings
from .hub_identity import Identity

VERSION = "v1"
ISSUER = "hub"
AUDIENCE = "planning"
MAX_LIFETIME = 600          # seconds; the hub issues 120, so a token claiming longer is not the hub's
LEEWAY = 5                  # clock skew allowed on `iat`
LIMITED_CAPABILITIES = frozenset({
    "features.read", "bugs.read.limited", "about.read", "inbox.read.own", "inbox.submit", "inbox.submit.feature", "inbox.edit.own"})


class TokenError(Exception):
    """The token is not acceptable; the message is for logs, not for the caller."""


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("not base64") from exc


def enabled() -> bool:
    return bool(settings.hub_planning_public_key)


def verify(token: str, project: str, now: float | None = None) -> Identity:
    """The identity a valid token stands for, in `project`. Raises TokenError for anything else."""
    if not enabled():
        raise TokenError("tokens are not configured")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != VERSION:
        raise TokenError("malformed")
    try:
        key = Ed25519PublicKey.from_public_bytes(_unb64(settings.hub_planning_public_key))
        key.verify(_unb64(parts[2]), f"{parts[0]}.{parts[1]}".encode())
    except (InvalidSignature, ValueError) as exc:
        raise TokenError("bad signature") from exc
    try:
        claims = json.loads(_unb64(parts[1]))
        email, caps = str(claims["sub"]).strip().lower(), claims["caps"]
        iat, exp = float(claims["iat"]), float(claims["exp"])
    except (ValueError, KeyError, TypeError) as exc:
        raise TokenError("bad claims") from exc
    now = time.time() if now is None else now
    if claims.get("iss") != ISSUER or claims.get("aud") != AUDIENCE:
        raise TokenError("wrong issuer or audience")
    if claims.get("project") != project:
        raise TokenError("for another project")
    if not (iat - LEEWAY <= now < exp) or exp - iat > MAX_LIFETIME:
        raise TokenError("expired or not yet valid")
    if not email or not isinstance(caps, list):
        raise TokenError("bad claims")
    # An app's person is never an editor, whatever a token claims: only the limited capabilities are honoured.
    held = frozenset(c for c in caps if c in LIMITED_CAPABILITIES)
    if not held:
        raise TokenError("no capabilities")
    return Identity(email, "app", bool(claims.get("vo")), held)
