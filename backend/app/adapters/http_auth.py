"""Login and sessions for people (dashboard, mobile, 3D view): session cookie, role-based permissions.

Devices do not speak HTTP at all: they reach the hub through the broker, with a certificate each.

Permissions are checked by FastAPI dependencies so an endpoint cannot forget to authenticate:
a route without a `Depends(...)` from this module is public by construction and easy to spot in review.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from ..domain.models import User
from ..domain.policy import allows
from .sqlite_store import Store

SESSION_COOKIE = "hp_session"
SESSION_TTL = timedelta(hours=12)
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}

MAX_LOGIN_FAILURES = 5
LOGIN_WINDOW_S = 300.0


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    # Hash even when the user does not exist, so response time does not reveal which usernames are real.
    scheme, salt_hex, digest_hex = (stored or f"scrypt${'00' * 16}${'00' * 32}").split("$")
    candidate = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(candidate, bytes.fromhex(digest_hex)) and stored is not None and scheme == "scrypt"


def token_hash(token: str) -> str:
    # Only the hash is stored: a leaked database does not hand out working sessions.
    return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()


def create_session(store: Store, username: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(tz=timezone.utc) + SESSION_TTL
    store.add_session(token_hash(token), username, expires.isoformat())
    return token


def bootstrap_owner(store: Store) -> None:
    """Create the first account. There is no built-in default password (ETSI EN 303 645, provision 5.1)."""
    if store.count_users() > 0:
        return
    username = os.getenv("HOMEPULSE_OWNER_USER", "owner")
    password = os.getenv("HOMEPULSE_OWNER_PASSWORD")
    generated = password is None
    if password is None:
        password = secrets.token_urlsafe(12)
    if len(password) < 10:
        raise RuntimeError("HOMEPULSE_OWNER_PASSWORD must be at least 10 characters")
    store.add_user(username, hash_password(password), "owner")
    if generated:
        print(f"[homepulse] First run: created account '{username}' with password: {password}", flush=True)
        print("[homepulse] It is shown only this once. Set HOMEPULSE_OWNER_PASSWORD to choose your own.", flush=True)


class LoginLimiter:
    """Small in-memory brake on password guessing: N failures per (address, username) per window."""

    def __init__(self) -> None:
        self._failures: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _recent(self, key: tuple[str, str]) -> deque[float]:
        failures = self._failures[key]
        while failures and failures[0] < time.monotonic() - LOGIN_WINDOW_S:
            failures.popleft()
        return failures

    def blocked(self, address: str, username: str) -> bool:
        with self._lock:
            return len(self._recent((address, username.lower()))) >= MAX_LOGIN_FAILURES

    def record_failure(self, address: str, username: str) -> None:
        with self._lock:
            self._recent((address, username.lower())).append(time.monotonic())

    def reset(self, address: str, username: str) -> None:
        with self._lock:
            self._failures.pop((address, username.lower()), None)


def user_from_cookie(store: Store, token: str | None) -> User | None:
    return store.get_session_user(token_hash(token)) if token else None


def require(permission: str):
    """Dependency factory: the caller must be logged in and their role must allow `permission`."""

    def dependency(request: Request) -> User:
        user = user_from_cookie(request.app.state.store, request.cookies.get(SESSION_COOKIE))
        if user is None:
            raise HTTPException(status_code=401, detail="login required")
        if not allows(user.role, permission):
            raise HTTPException(status_code=403, detail=f"your role ({user.role}) may not do this")
        return user

    return dependency
