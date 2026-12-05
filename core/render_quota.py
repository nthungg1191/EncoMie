"""
Per-day render quota for the Free plan (`Entitlements.max_videos`).

Enforced client-side, in the same spirit and with the same residual risk as
the other entitlement clamps in core/entitlements.py: it stops a casual free
user from exceeding the daily cap, not a determined one who edits/deletes the
local counter file.

The count is scoped to BOTH the calendar date and the active licence key: it
resets at midnight, and each key has its own tally for the day. Rendering on a
Pro key then activating a Free key to test starts the Free key from zero
instead of inheriting the Pro key's renders (and switching back keeps each
key's own count).

File shape: ``{"date": "YYYY-MM-DD", "keys": {"<tag>": <count>}}``.
"""

import json
import hashlib
import logging
from pathlib import Path
from datetime import date

from core.app_paths import app_data_dir, atomic_write_json, file_lock

logger = logging.getLogger(__name__)


def _quota_path() -> Path:
    return app_data_dir() / "render_quota.json"


def _quota_lock_path() -> Path:
    return _quota_path().with_suffix(".lock")


def _key_tag(key: str) -> str:
    key = (key or "").strip()
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] if key else "_"


def _load_today_unlocked() -> dict[str, int]:
    """Read today's `{tag: count}` without acquiring the lock.

    Raises `OSError` on transient I/O errors so write callers never wipe existing keys.
    Returns `{}` when the file is missing, from another day, or corrupt JSON.
    """
    p = _quota_path()
    if not p.exists():
        return {}
    raw_text = p.read_text(encoding="utf-8")
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, ValueError) as e:
        logger.warning("[render_quota] Quota JSON corrupt (%s); resetting today's counters.", e)
        return {}
    if not isinstance(data, dict):
        logger.warning("[render_quota] Quota JSON is not an object; resetting today's counters.")
        return {}
    if str(data.get("date", "")) != date.today().isoformat():
        return {}
    keys = data.get("keys")
    if isinstance(keys, dict):
        parsed: dict[str, int] = {}
        for k, v in keys.items():
            try:
                parsed[str(k)] = max(0, int(v))
            except (TypeError, ValueError):
                continue
        return parsed
    # Old single-count shape (no per-key breakdown): attribute it to the
    # unknown-key bucket so it doesn't count against any real key.
    if "count" in data:
        try:
            return {"_": max(0, int(data.get("count", 0)))}
        except (TypeError, ValueError):
            return {}
    return {}


def _save_today_unlocked(keys: dict[str, int]) -> None:
    atomic_write_json(
        _quota_path(),
        {"date": date.today().isoformat(), "keys": keys},
        indent=2,
    )


def _load_today() -> dict[str, int]:
    """`{tag: count}` for today (empty if the file is missing / from another day / unreadable)."""
    try:
        with file_lock(_quota_lock_path()):
            return _load_today_unlocked()
    except (TimeoutError, OSError) as e:
        logger.warning("[render_quota] Failed to read quota file: %s", e)
        return {}


def _save_today(keys: dict[str, int]) -> None:
    try:
        with file_lock(_quota_lock_path()):
            _save_today_unlocked(keys)
    except Exception as e:
        logger.warning("[render_quota] Failed to save quota file: %s", e)


def today_count(key: str = "") -> int:
    """Videos rendered today under `key`."""
    return _load_today().get(_key_tag(key), 0)


def remaining_today(max_videos: int, key: str = "") -> int:
    """Videos still allowed today. `max_videos < 0` means unlimited (returns -1)."""
    if max_videos is None or max_videos < 0:
        return -1
    return max(0, max_videos - today_count(key))


def record_render(key: str = "") -> int:
    """Call once per successfully completed render. Returns the new count for `key`."""
    try:
        with file_lock(_quota_lock_path()):
            keys = _load_today_unlocked()
            tag = _key_tag(key)
            keys[tag] = keys.get(tag, 0) + 1
            _save_today_unlocked(keys)
            return keys[tag]
    except (TimeoutError, OSError) as e:
        logger.warning("[render_quota] Skipping record_render due to lock/IO error: %s", e)
        return 0


def reserve_render(max_videos: int, key: str = "") -> tuple[bool, int]:
    """Atomically check and reserve 1 daily render slot under `key`.

    Returns `(True, -1)` when unlimited (`max_videos is None or max_videos < 0`),
    `(True, new_count)` when reserved, or `(False, current_count)` when cap reached.
    """
    if max_videos is None or max_videos < 0:
        return True, -1
    try:
        with file_lock(_quota_lock_path()):
            keys = _load_today_unlocked()
            tag = _key_tag(key)
            current = keys.get(tag, 0)
            if current < max_videos:
                new_count = current + 1
                keys[tag] = new_count
                _save_today_unlocked(keys)
                return True, new_count
            return False, current
    except (TimeoutError, OSError) as e:
        logger.warning("[render_quota] Failed to reserve render slot (fail-closed): %s", e)
        return False, 0


def release_render(key: str = "") -> int:
    """Atomically refund 1 reserved render slot for `key` (minimum 0)."""
    try:
        with file_lock(_quota_lock_path()):
            keys = _load_today_unlocked()
            tag = _key_tag(key)
            current = keys.get(tag, 0)
            new_count = max(0, current - 1)
            if new_count != current:
                keys[tag] = new_count
                _save_today_unlocked(keys)
            return new_count
    except (TimeoutError, OSError) as e:
        logger.warning("[render_quota] Failed to release render slot: %s", e)
        return 0
