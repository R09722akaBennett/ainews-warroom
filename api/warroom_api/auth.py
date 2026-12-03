"""Bearer-token store and per-token rate limiter."""

import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

TOKEN_PREFIX = "wr_"


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest stored in place of the token.

    The tokens are 256-bit random strings, so a fast hash is enough; a slow
    password hash would only add latency to every request.
    """
    return hashlib.sha256(token.encode()).hexdigest()


class TokenStore:
    """Read-through view of the token file.

    The file is re-read when its mtime changes, so ``token create`` and
    ``token revoke`` take effect without restarting the service.
    """

    def __init__(self, path: Path):
        self.path = path
        self._mtime = None
        self._tokens: list = []

    def _load(self) -> list:
        try:
            mtime = self.path.stat().st_mtime_ns
        except FileNotFoundError:
            self._mtime, self._tokens = None, []
            return self._tokens
        if mtime != self._mtime:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._tokens = data.get("tokens", [])
            self._mtime = mtime
        return self._tokens

    def authenticate(self, token: str) -> str | None:
        """Return the token id for a valid, unrevoked token, else None."""
        digest = hash_token(token)
        found = None
        for entry in self._load():
            # Compare every entry so timing does not reveal which one matched.
            if hmac.compare_digest(entry["hash"], digest) and not entry.get("revoked"):
                found = entry["id"]
        return found


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    if not path.exists():
        return {"tokens": []}
    return json.loads(path.read_text(encoding="utf-8"))


def create_token(path: Path, token_id: str) -> str:
    """Create a token and return it. The plaintext is never stored."""
    data = _read(path)
    if any(t["id"] == token_id for t in data["tokens"]):
        raise ValueError(f"token id already exists: {token_id}")
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    data["tokens"].append(
        {
            "id": token_id,
            "hash": hash_token(token),
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "revoked": False,
        }
    )
    _write(path, data)
    return token


def revoke_token(path: Path, token_id: str) -> None:
    data = _read(path)
    for entry in data["tokens"]:
        if entry["id"] == token_id:
            entry["revoked"] = True
            _write(path, data)
            return
    raise ValueError(f"no such token id: {token_id}")


def list_tokens(path: Path) -> list:
    return [
        {k: t[k] for k in ("id", "created_at", "revoked")} for t in _read(path)["tokens"]
    ]


class RateLimiter:
    """Sliding-window limiter, one window per token id."""

    def __init__(self, limit: int = 60, window: float = 60.0, clock=time.monotonic):
        self.limit = limit
        self.window = window
        self.clock = clock
        self._hits: dict = {}

    def check(self, key: str) -> int:
        """Record a hit; return 0 if allowed, else seconds until a slot frees."""
        now = self.clock()
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, int(self.window - (now - hits[0])) + 1)
        hits.append(now)
        return 0
