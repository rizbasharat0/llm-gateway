"""Team authentication: the API key is hashed and compared against the configured hashes."""

from __future__ import annotations

import hashlib
import hmac

from .config import Team


class TeamDirectory:
    def __init__(self, teams: list[Team]):
        self._by_hash = {t.key_sha256.lower(): t for t in teams}

    def authenticate(self, authorization: str | None) -> Team | None:
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        key = authorization[7:].strip()
        digest = hashlib.sha256(key.encode()).hexdigest()
        # Look up by hash, then compare in constant time.
        team = self._by_hash.get(digest)
        if team and hmac.compare_digest(team.key_sha256.lower(), digest):
            return team
        return None
