import hashlib
import secrets
import time
from collections import defaultdict, deque
from typing import Deque, Dict

# Unambiguous Crockford-like alphabet (no 0/O, 1/I/L) for printed box inserts
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def generate_box_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    return f"BOX-{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.strip().upper() if ch.isalnum())


def hash_code(code: str, salt: str) -> str:
    normalized = normalize_code(code)
    return hashlib.sha256(f"{salt}:{normalized}".encode("utf-8")).hexdigest()


class FailedAttemptLimiter:
    """Sliding-window rate limiter to block brute-force code guessing."""

    def __init__(self, window_seconds: int = 60) -> None:
        self.window_seconds = window_seconds
        self._attempts: Dict[str, Deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> Deque[float]:
        q = self._attempts[key]
        cutoff = now - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def is_blocked(self, key: str, max_attempts: int) -> bool:
        now = time.monotonic()
        q = self._prune(key, now)
        return len(q) >= max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        q = self._prune(key, now)
        q.append(now)

    def clear(self, key: str) -> None:
        self._attempts.pop(key, None)
