# ============================================================
#  store.py - small shared helpers: JSON cache, API budgets, HTTP
# ============================================================
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

import requests

from config import DATA_DIR, offline_enabled

logger = logging.getLogger(__name__)
os.makedirs(DATA_DIR, exist_ok=True)

_lock = threading.Lock()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def path(name: str) -> str:
    return os.path.join(DATA_DIR, name)


def read_json(name: str, default=None):
    p = path(name)
    if not os.path.exists(p):
        return default
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        logger.warning("Could not read %s: %s", p, e)
        return default


def write_json(name: str, obj) -> None:
    p = path(name)
    tmp = p + ".tmp"
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, p)


# ── Budgets (daily or monthly request counters) ───────────────
class Budget:
    """Counts requests per day or per month and persists them."""

    def __init__(self, provider: str, limit: int, period: str = "day"):
        self.provider = provider
        self.limit = limit
        self.period = period

    def _key(self) -> str:
        n = now_utc()
        return n.strftime("%Y-%m-%d") if self.period == "day" else n.strftime("%Y-%m")

    def used(self) -> int:
        data = read_json("budget.json", {}) or {}
        rec = data.get(self.provider, {})
        return int(rec.get("used", 0)) if rec.get("period") == self._key() else 0

    def remaining(self) -> int:
        return max(0, self.limit - self.used())

    def spend(self, n: int = 1) -> None:
        data = read_json("budget.json", {}) or {}
        rec = data.get(self.provider, {})
        used = int(rec.get("used", 0)) if rec.get("period") == self._key() else 0
        data[self.provider] = {"period": self._key(), "used": used + n}
        write_json("budget.json", data)


# ── HTTP with retry, pacing and no secrets in logs ────────────
_last_call: dict[str, float] = {}


class Resp:
    def __init__(self, ok: bool, status: int = 0, data=None, error: str = "", headers=None):
        self.ok = ok
        self.status = status
        self.data = data
        self.error = error
        self.headers = headers or {}

    def __bool__(self):
        return self.ok


def http_get(url: str, *, headers=None, params=None, provider: str = "", min_interval: float = 0.0,
             retries: int = 3, timeout: int = 20) -> Resp:
    """GET with pacing (min_interval seconds between calls of one provider) and retries.
    The key travels in headers/params, never in the logged URL.

    Offline mode returns before any network operation. This is a hard guard for
    every provider that uses this helper, not just an optional fallback.
    """
    if offline_enabled():
        return Resp(False, 0, error="offline mode: network requests disabled")
    last_err = ""
    for attempt in range(retries):
        if min_interval and provider:
            wait = min_interval - (time.time() - _last_call.get(provider, 0))
            if wait > 0:
                time.sleep(wait)
        try:
            r = requests.get(url, headers=headers, params=params, timeout=timeout)
            _last_call[provider] = time.time()
        except requests.RequestException as e:
            last_err = f"network error: {type(e).__name__}"
            logger.warning("%s %s (try %d/%d)", provider or url, last_err, attempt + 1, retries)
            time.sleep(2 ** attempt)
            continue

        if r.status_code == 429:
            retry_after = r.headers.get("Retry-After") or r.headers.get("X-RequestCounter-Reset")
            try:
                delay = min(70, max(5, int(float(retry_after))))
            except (TypeError, ValueError):
                delay = 30
            last_err = "rate limited (429)"
            logger.warning("%s rate limited, waiting %ss", provider, delay)
            time.sleep(delay)
            continue
        if r.status_code in (401, 403):
            return Resp(False, r.status_code, error=f"{r.status_code}: key rejected or plan has no access", headers=r.headers)
        if r.status_code == 404:
            return Resp(False, 404, error="404: endpoint or id not found", headers=r.headers)
        if r.status_code >= 500:
            last_err = f"server error {r.status_code}"
            time.sleep(2 ** attempt)
            continue
        if not r.ok:
            return Resp(False, r.status_code, error=f"HTTP {r.status_code}", headers=r.headers)
        try:
            return Resp(True, r.status_code, data=r.json(), headers=r.headers)
        except ValueError:
            return Resp(False, r.status_code, error="response was not JSON", headers=r.headers)
    return Resp(False, 0, error=last_err or "failed")
