"""Password hashing, JWT, expiring rate limits, OTP challenges, and feature gating helpers."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

PBKDF2_ITERATIONS = 200_000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("password_too_short")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not password:
        return False
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations)).hex()
        return hmac.compare_digest(candidate, digest)
    except Exception:  # noqa: BLE001
        return False


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_access_token(user, settings) -> str:
    now = utcnow()
    payload: dict[str, Any] = {
        "sub": str(user.id),
        "role": user.role_key,
        "status": user.status,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_minutes)).timestamp()),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str, settings) -> dict | None:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except Exception:  # noqa: BLE001
        return None


class RateLimiter:
    """In-memory TTL buckets. Production needs shared Redis storage (documented in GAP_REPORT)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            bucket = [t for t in self._hits.get(key, []) if now - t < window_seconds]
            if len(bucket) >= limit:
                retry = max(1, int(window_seconds - (now - bucket[0])) + 1)
                self._hits[key] = bucket
                return False, retry
            bucket.append(now)
            self._hits[key] = bucket
            return True, 0

    def count(self, key: str, window_seconds: int) -> int:
        now = time.time()
        with self._lock:
            bucket = [t for t in self._hits.get(key, []) if now - t < window_seconds]
            self._hits[key] = bucket
            return len(bucket)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


class OtpStore:
    """One-time codes with TTL and attempt limits. Values are hashed; codes never stored in plain text."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}

    def issue(self, mobile: str, ttl_seconds: int, code: str | None = None) -> dict:
        code = code or f"{secrets.randbelow(1_000_000):06d}"
        now = time.time()
        record = {
            "code_hash": sha256_hex(code),
            "expires_at": now + ttl_seconds,
            "attempts": 0,
            "used": False,
            "issued_at": now,
        }
        with self._lock:
            self._items[mobile] = record
        return {"code": code, "expiresIn": ttl_seconds}

    def verify(self, mobile: str, code: str, max_attempts: int = 5) -> tuple[bool, str]:
        now = time.time()
        with self._lock:
            rec = self._items.get(mobile)
            if not rec:
                return False, "OTP_NOT_FOUND"
            if rec["used"]:
                return False, "OTP_ALREADY_USED"
            if now >= rec["expires_at"]:
                return False, "OTP_EXPIRED"
            if rec["attempts"] >= max_attempts:
                return False, "OTP_ATTEMPTS_EXCEEDED"
            rec["attempts"] += 1
            if not hmac.compare_digest(rec["code_hash"], sha256_hex(str(code))):
                return False, "OTP_INVALID"
            rec["used"] = True
            return True, "OK"

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class CircuitBreaker:
    """Simple in-memory circuit breaker for gateway downstream calls."""

    def __init__(self, threshold: int = 5, reset_seconds: int = 60):
        self.threshold = threshold
        self.reset_seconds = reset_seconds
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            st = self._state.get(key)
            if not st:
                return True, 0
            if st["open_until"] and now < st["open_until"]:
                return False, int(st["open_until"] - now) + 1
            if st["open_until"] and now >= st["open_until"]:
                self._state[key] = {"failures": 0, "open_until": 0}
            return True, 0

    def record_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            st = self._state.setdefault(key, {"failures": 0, "open_until": 0})
            st["failures"] += 1
            if st["failures"] >= self.threshold:
                st["open_until"] = now + self.reset_seconds

    def record_success(self, key: str) -> None:
        with self._lock:
            self._state[key] = {"failures": 0, "open_until": 0}

    def state(self, key: str) -> dict:
        with self._lock:
            return dict(self._state.get(key, {"failures": 0, "open_until": 0}))

    def clear(self) -> None:
        with self._lock:
            self._state.clear()
