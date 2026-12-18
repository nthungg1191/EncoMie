import os
import sys
import hmac
import json
import time
import uuid
import hashlib
import logging
import platform
import requests
from enum import Enum
from pathlib import Path
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional, Dict, Any

from core.app_paths import app_data_dir, atomic_write_json, file_lock, is_frozen_build
from core.version import APP_VERSION
from core.security import (
    is_debugger_present,
    scan_suspicious_processes,
    get_windows_machine_guid,
    compute_hmac_signature,
    compute_cache_hmac,
    verify_license_token,
    generate_nonce,
)
from core.hardware_id import (
    get_stable_machine_id,
    get_legacy_machine_id,
    get_smbios_uuid,
)

logger = logging.getLogger(__name__)


class LicenseStatus(Enum):
    VALID = "valid"
    EXPIRED = "expired"
    INVALID = "invalid"
    REVOKED = "revoked"
    NOT_FOUND = "not_found"
    SERVER_ERROR = "server_error"
    SECURITY_VIOLATION = "security_violation"


def _dt_from_ms(ms: Optional[int]) -> Optional[datetime]:
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except Exception:
        return None


@dataclass
class LicenseInfo:
    status: LicenseStatus
    key: str = ""
    machine_id: str = ""
    plan: str = ""
    features: Dict[str, Any] = field(default_factory=dict)
    expires_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    max_devices: int = 1
    last_verified: Optional[datetime] = None
    token_expires_at: Optional[datetime] = None
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return self.status == LicenseStatus.VALID


class LicenseManager:
    DEFAULT_API_URL = "https://encomie-server.19novemberrr.workers.dev"

    # Running several EncoMie processes at once on the same machine is a
    # supported workflow (e.g. parallel batches), not something to lock out.
    # But each instance's own periodic heartbeat (main window: every ~12 min;
    # worker: every >=60s while rendering) hits the network independently, so
    # N instances meant N times the /verify traffic for the exact same
    # key+machine. All instances share the same license.json, and a token
    # carries the server's issue time (`iat`), so a non-forced check can just
    # trust a cache another process (or this one) refreshed within this window
    # instead of repeating the round-trip. The trade-off is detection latency:
    # a revocation is noticed up to this long late during active use, which for
    # a desktop tool is fine. force_refresh=True (pre-render, dialog open)
    # always bypasses this.
    HEARTBEAT_COALESCE_MS = 600_000

    def __init__(self, api_url: Optional[str] = None):
        if api_url:
            raw_url = api_url
        elif not is_frozen_build():
            raw_url = os.environ.get("LICENSE_API_URL", self.DEFAULT_API_URL)
        else:
            raw_url = self.DEFAULT_API_URL
        self.API_BASE_URL = raw_url.rstrip("/")
        self._machine_id = self.get_machine_id()
        self._legacy_machine_id = self.get_legacy_machine_id()
        self._cache_file = self._get_cache_filepath()

    # ------------------------------------------------------------------ #
    # Hardware identity
    # ------------------------------------------------------------------ #

    @staticmethod
    def _hw_components() -> Dict[str, str]:
        comps = {
            "machine_guid": get_windows_machine_guid(),
            "node": platform.node(),
            "arch": platform.machine(),
            "cpu": platform.processor(),
            "mac": str(uuid.getnode()),
            "smbios_uuid": get_smbios_uuid() or "",
            "hwid_v2": get_stable_machine_id(),
        }
        return comps

    @classmethod
    def get_machine_id(cls) -> str:
        """Stable 32-char HWID v2 derived from physical hardware attributes (SMBIOS, board, CPU, disk)."""
        return get_stable_machine_id()

    @classmethod
    def get_legacy_machine_id(cls) -> str:
        """Legacy HWID v1 for backward compatibility with older Windows 10/11 activations."""
        return get_legacy_machine_id()

    # ------------------------------------------------------------------ #
    # Local cache
    # ------------------------------------------------------------------ #

    def _get_cache_filepath(self) -> Path:
        return app_data_dir() / "license.json"

    def _cache_lock_path(self) -> Path:
        return self._cache_file.with_suffix(".lock")

    def _clear_cache_unlocked(self):
        try:
            if self._cache_file.exists():
                self._cache_file.unlink()
        except Exception as e:
            logger.warning("[LicenseManager] Failed to clear cache: %s", e)

    def _save_cache(
        self,
        key: str,
        token: str,
        machine_id: Optional[str] = None,
        max_seen_ms: Optional[int] = None,
    ):
        mid = machine_id or self._machine_id
        try:
            with file_lock(self._cache_lock_path()):
                existing_max_seen = 0
                if self._cache_file.exists():
                    try:
                        existing = json.loads(self._cache_file.read_text(encoding="utf-8"))
                        if isinstance(existing, dict) and existing.get("max_seen_ms") is not None:
                            existing_max_seen = int(existing["max_seen_ms"])
                    except Exception:
                        existing_max_seen = 0

                new_max_seen = max(existing_max_seen, int(max_seen_ms or 0), int(time.time() * 1000))
                saved_at = datetime.now().isoformat()
                checksum = compute_cache_hmac(key, mid, saved_at, token, max_seen_ms=new_max_seen)
                payload = {
                    "key": key,
                    "machine_id": mid,
                    "token": token,
                    "saved_at": saved_at,
                    "max_seen_ms": new_max_seen,
                    "checksum": checksum,
                }
                atomic_write_json(self._cache_file, payload, indent=2)
        except Exception as e:
            logger.warning("[LicenseManager] Warning: failed to save cache: %s", e)

    def _update_cache_if_key_matches(
        self,
        expected_key: str,
        token: str,
        machine_id: Optional[str] = None,
        max_seen_ms: Optional[int] = None,
    ) -> bool:
        """
        Conditionally refresh license.json ONLY if the file still exists and
        still holds `expected_key`. Prevents an in-flight /verify response from
        resurrecting a deactivated cache or clobbering a newly activated key.
        """
        mid = machine_id or self._machine_id
        try:
            with file_lock(self._cache_lock_path()):
                if not self._cache_file.exists():
                    return False
                try:
                    existing = json.loads(self._cache_file.read_text(encoding="utf-8"))
                except Exception:
                    return False
                if not isinstance(existing, dict) or existing.get("key") != expected_key:
                    return False

                try:
                    existing_max_seen = int(existing.get("max_seen_ms") or 0)
                except (TypeError, ValueError):
                    existing_max_seen = 0

                new_max_seen = max(existing_max_seen, int(max_seen_ms or 0), int(time.time() * 1000))
                saved_at = datetime.now().isoformat()
                checksum = compute_cache_hmac(expected_key, mid, saved_at, token, max_seen_ms=new_max_seen)
                payload = {
                    "key": expected_key,
                    "machine_id": mid,
                    "token": token,
                    "saved_at": saved_at,
                    "max_seen_ms": new_max_seen,
                    "checksum": checksum,
                }
                atomic_write_json(self._cache_file, payload, indent=2)
                return True
        except Exception as e:
            logger.warning("[LicenseManager] Failed conditional cache update: %s", e)
            return True

    def _advance_max_seen_ms(self, expected_key: str, new_now_ms: int) -> None:
        """
        Persist a monotonically advancing high-water timestamp while offline so
        rolling the OS clock back after extended offline use is detected.
        """
        try:
            with file_lock(self._cache_lock_path()):
                if not self._cache_file.exists():
                    return
                try:
                    existing = json.loads(self._cache_file.read_text(encoding="utf-8"))
                except Exception:
                    return
                if not isinstance(existing, dict) or existing.get("key") != expected_key:
                    return

                key = existing.get("key", "")
                token = existing.get("token", "")
                saved_at = existing.get("saved_at", "")
                mid = existing.get("machine_id", "")
                stored_checksum = existing.get("checksum")
                if not isinstance(stored_checksum, str) or not stored_checksum:
                    return

                has_max_seen = "max_seen_ms" in existing and existing.get("max_seen_ms") is not None
                try:
                    cur_max_seen = int(existing["max_seen_ms"]) if has_max_seen else None
                except (TypeError, ValueError):
                    return

                expected_hmac = compute_cache_hmac(key, mid, saved_at, token, max_seen_ms=cur_max_seen)
                if not hmac.compare_digest(expected_hmac, stored_checksum):
                    return

                if cur_max_seen is not None and new_now_ms <= cur_max_seen:
                    return

                updated_max_seen = max(cur_max_seen or 0, int(new_now_ms))
                existing["max_seen_ms"] = updated_max_seen
                existing["checksum"] = compute_cache_hmac(
                    key, mid, saved_at, token, max_seen_ms=updated_max_seen
                )
                atomic_write_json(self._cache_file, existing, indent=2)
        except Exception as e:
            logger.warning("[LicenseManager] Failed to advance offline max_seen_ms: %s", e)

    def _load_cache(self) -> Optional[Dict[str, Any]]:
        try:
            with file_lock(self._cache_lock_path()):
                if not self._cache_file.exists():
                    return None
                try:
                    raw_text = self._cache_file.read_text(encoding="utf-8")
                except OSError as e:
                    logger.warning("[LicenseManager] Cache temporarily unreadable (%s); keeping file.", e)
                    return None

                try:
                    payload = json.loads(raw_text)
                except (json.JSONDecodeError, ValueError) as e:
                    logger.warning("[LicenseManager] Cache JSON corrupt (%s); clearing.", e)
                    self._clear_cache_unlocked()
                    return None

                if not isinstance(payload, dict):
                    logger.warning("[LicenseManager] Cache payload is not a dict; clearing.")
                    self._clear_cache_unlocked()
                    return None

                key = payload.get("key", "")
                token = payload.get("token", "")
                saved_at = payload.get("saved_at", "")
                mid = payload.get("machine_id", "")
                stored_checksum = payload.get("checksum")
                if not isinstance(stored_checksum, str) or not stored_checksum:
                    logger.warning("[Security] Local license cache missing checksum; clearing.")
                    self._clear_cache_unlocked()
                    return None

                has_max_seen = "max_seen_ms" in payload and payload.get("max_seen_ms") is not None
                try:
                    max_seen_val = int(payload["max_seen_ms"]) if has_max_seen else None
                except (TypeError, ValueError):
                    logger.warning("[Security] Local license cache has invalid max_seen_ms; clearing.")
                    self._clear_cache_unlocked()
                    return None

                expected = compute_cache_hmac(key, mid, saved_at, token, max_seen_ms=max_seen_val)
                if not hmac.compare_digest(expected, stored_checksum):
                    logger.warning("[Security] Local license cache checksum mismatch - file was edited.")
                    self._clear_cache_unlocked()
                    return None
                return payload
        except (TimeoutError, OSError) as e:
            logger.warning("[LicenseManager] Cache lock/IO error (%s); keeping file.", e)
            return None

    def _clear_cache(self):
        try:
            with file_lock(self._cache_lock_path()):
                self._clear_cache_unlocked()
        except Exception as e:
            logger.warning("[LicenseManager] Failed to clear cache: %s", e)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _run_security_audit(self, deep: bool = False) -> Optional[LicenseInfo]:
        """
        Fast anti-tamper check. `deep=True` also runs the ~150ms process scan
        (`tasklist`); the periodic/render-path callers pass deep=False because
        the UI's realtime watchdog already scans processes continuously.
        """
        if is_debugger_present():
            return LicenseInfo(status=LicenseStatus.SECURITY_VIOLATION,
                               raw_data={"error": {"message": "Debugger detected. App execution restricted."}})
        if deep:
            proc = scan_suspicious_processes()
            if proc:
                return LicenseInfo(status=LicenseStatus.SECURITY_VIOLATION,
                                   raw_data={"error": {"message": f"Suspicious process '{proc}' detected."}})
        return None

    def _signed_body(self, key: str, extra: Optional[Dict[str, Any]] = None, machine_id_override: Optional[str] = None) -> Dict[str, Any]:
        mid = machine_id_override or self._machine_id
        nonce = generate_nonce()
        timestamp = int(time.time() * 1000)
        signature = compute_hmac_signature(f"{key}|{mid}|{nonce}|{timestamp}")
        body = {"key": key, "machine_id": mid, "nonce": nonce,
                "timestamp": timestamp, "signature": signature,
                "hw_components": self._hw_components()}
        if extra:
            body.update(extra)
        return body

    def _info_from_token(self, key: str, claims: Dict[str, Any], *, offline: bool = False) -> LicenseInfo:
        return LicenseInfo(
            status=LicenseStatus.VALID,
            key=key,
            machine_id=claims.get("machine_id", self._machine_id),
            plan=claims.get("plan", ""),
            features=claims.get("features", {}) or {},
            expires_at=_dt_from_ms(claims.get("license_expires_at")),
            created_at=_dt_from_ms(claims.get("created_at")),
            max_devices=claims.get("max_devices", 1) or 1,
            last_verified=None if offline else datetime.now(),
            token_expires_at=_dt_from_ms(claims.get("exp")),
            raw_data=claims,
        )

    def _validate_claims(
        self,
        key: str,
        claims: Dict[str, Any],
        *,
        check_token_exp: bool = False,
    ) -> Optional[LicenseInfo]:
        """Return a non-VALID LicenseInfo if the token claims fail a local check, else None."""
        claimed_mid = claims.get("machine_id")
        valid_mids = {self._machine_id, self._legacy_machine_id}
        if claimed_mid not in valid_mids:
            return LicenseInfo(
                status=LicenseStatus.INVALID,
                key=key,
                raw_data={"error": {"message": "License token is bound to another machine."}},
            )

        claimed_key_hash = claims.get("key_hash")
        if claimed_key_hash is not None:
            expected_key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(expected_key_hash, str(claimed_key_hash).lower()):
                return LicenseInfo(
                    status=LicenseStatus.INVALID,
                    key=key,
                    raw_data={"error": {"message": "License token key binding mismatch."}},
                )

        status = str(claims.get("status", "")).lower()
        if status == "revoked":
            return LicenseInfo(status=LicenseStatus.REVOKED, key=key)
        if status == "expired":
            return LicenseInfo(
                status=LicenseStatus.EXPIRED,
                key=key,
                expires_at=_dt_from_ms(claims.get("license_expires_at")),
            )
        if status != "active":
            return LicenseInfo(
                status=LicenseStatus.INVALID,
                key=key,
                raw_data={"error": {"message": f"Invalid license token status: {status!r}"}},
            )

        now_ms = int(time.time() * 1000)
        lic_exp = claims.get("license_expires_at")
        if lic_exp is not None:
            try:
                lic_exp_ms = int(lic_exp)
            except (TypeError, ValueError):
                return LicenseInfo(
                    status=LicenseStatus.INVALID,
                    key=key,
                    raw_data={"error": {"message": "Invalid license_expires_at claim."}},
                )
            if lic_exp_ms > 0 and now_ms > lic_exp_ms:
                return LicenseInfo(
                    status=LicenseStatus.EXPIRED,
                    key=key,
                    expires_at=_dt_from_ms(lic_exp_ms),
                )

        if check_token_exp:
            raw_exp = claims.get("exp")
            if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)) or int(raw_exp) <= 0:
                return LicenseInfo(
                    status=LicenseStatus.INVALID,
                    key=key,
                    raw_data={"error": {"message": "Invalid or missing token exp claim."}},
                )
            exp_ms = int(raw_exp)
            if exp_ms <= now_ms:
                return LicenseInfo(
                    status=LicenseStatus.EXPIRED,
                    key=key,
                    token_expires_at=_dt_from_ms(exp_ms),
                    raw_data={"error": {"message": "Server returned an expired license token."}},
                )
        return None

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def activate(self, key: str) -> LicenseInfo:
        sec = self._run_security_audit(deep=True)
        if sec:
            return sec

        clean_key = key.strip().upper()
        if not clean_key:
            return LicenseInfo(status=LicenseStatus.INVALID)

        try:
            resp = requests.post(
                f"{self.API_BASE_URL}/api/license/activate",
                json=self._signed_body(clean_key, {"app_version": APP_VERSION}),
                timeout=(4, 8),
            )
            if resp.status_code >= 500:
                logger.warning("[LicenseManager] Activation HTTP %s", resp.status_code)
                raw_5xx = {}
                try:
                    parsed_5xx = resp.json()
                    if isinstance(parsed_5xx, dict):
                        raw_5xx = parsed_5xx
                except ValueError:
                    pass
                return LicenseInfo(status=LicenseStatus.SERVER_ERROR, raw_data=raw_5xx)
            data = resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("[LicenseManager] Activation network/parse error: %s", e)
            return LicenseInfo(status=LicenseStatus.SERVER_ERROR)

        if not isinstance(data, dict):
            logger.warning("[LicenseManager] Activation returned non-dict JSON")
            return LicenseInfo(status=LicenseStatus.SERVER_ERROR)

        if resp.status_code == 200 and data.get("success"):
            data_obj = data.get("data") if isinstance(data.get("data"), dict) else {}
            token = data_obj.get("token", "")
            claims = verify_license_token(token)
            if not claims:
                return LicenseInfo(
                    status=LicenseStatus.SECURITY_VIOLATION,
                    raw_data={"error": {"message": "Server response signature invalid. Possible proxy interception."}},
                )
            bad = self._validate_claims(clean_key, claims, check_token_exp=True)
            if bad:
                return bad
            try:
                iat_val = int(claims.get("iat") or 0) or None
            except (TypeError, ValueError):
                iat_val = None
            self._save_cache(
                clean_key,
                token,
                machine_id=claims.get("machine_id", self._machine_id),
                max_seen_ms=iat_val,
            )
            return self._info_from_token(clean_key, claims)

        err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
        err_code = err_obj.get("code", "")
        if err_code == "LICENSE_REVOKED":
            self._clear_cache()
            return LicenseInfo(status=LicenseStatus.REVOKED, raw_data=data)
        if err_code == "LICENSE_EXPIRED":
            return LicenseInfo(status=LicenseStatus.EXPIRED, raw_data=data)
        return LicenseInfo(status=LicenseStatus.INVALID, raw_data=data)

    def fetch_system_status_etag(
        self, etag: str = "", timeout: float = 4.0
    ) -> tuple[bool, Optional[dict], str]:
        """Conditional GET /api/system/status using ETag / If-None-Match (0 D1 reads).

        Returns `(changed, maintenance_dict_or_None, new_etag)`:
        - `(False, None, etag)` on HTTP 304 Not Modified or network error.
        - `(True, maint_dict, new_etag)` when enabled (`mode in notice|soft|hard`).
        - `(True, None, new_etag)` when server returned `mode == 'off'`.
        """
        headers = {"If-None-Match": etag} if etag else {}
        try:
            resp = requests.get(
                f"{self.API_BASE_URL}/api/system/status",
                headers=headers,
                timeout=(2.5, timeout),
                allow_redirects=False,
            )
            if resp.status_code == 304:
                return False, None, etag
            if resp.status_code != 200:
                return False, None, etag
            new_etag = str(resp.headers.get("ETag") or "").strip() if hasattr(resp, "headers") else ""
            data = resp.json()
            if not isinstance(data, dict) or not data.get("success"):
                return False, None, etag
            payload = data.get("data")
            if not isinstance(payload, dict):
                return False, None, etag
            maint = payload.get("maintenance")
            if isinstance(maint, dict) and maint.get("enabled") and maint.get("mode") in ("notice", "soft", "hard"):
                return True, maint, new_etag
            return True, None, new_etag
        except Exception:
            return False, None, etag

    def fetch_system_status(self, timeout: float = 4.0) -> Optional[dict]:
        """Fetch public Edge maintenance status (GET /api/system/status, 0 D1 reads).

        Returns the `maintenance` dict when enabled (`mode != 'off'`), else None.
        Never raises; fails silently when offline.
        """
        changed, maint, _ = self.fetch_system_status_etag(etag="", timeout=timeout)
        return maint if changed else None

    def check_license(self, force_refresh: bool = False) -> LicenseInfo:
        sec = self._run_security_audit()
        if sec:
            return sec

        cached = self._load_cache()
        if not cached:
            return LicenseInfo(status=LicenseStatus.NOT_FOUND)

        cached_key = cached.get("key", "")
        claims = verify_license_token(cached.get("token", ""))
        if not claims:
            logger.warning("[Security] Cached license token failed signature verification; clearing.")
            self._clear_cache()
            return LicenseInfo(status=LicenseStatus.NOT_FOUND)

        bad = self._validate_claims(cached_key, claims)
        if bad:
            if bad.status in (LicenseStatus.REVOKED, LicenseStatus.INVALID):
                self._clear_cache()
            return bad

        try:
            max_seen_ms = int(cached.get("max_seen_ms") or 0)
        except (TypeError, ValueError):
            max_seen_ms = 0
        try:
            iat_ms = int(claims.get("iat") or 0)
        except (TypeError, ValueError):
            iat_ms = 0
        try:
            exp_ms = int(claims.get("exp") or 0)
        except (TypeError, ValueError):
            exp_ms = 0

        # Coalesce: skip the round-trip if the shared cache was refreshed very
        # recently — by this process's own last check, or another instance's.
        now_ms = int(time.time() * 1000)
        age_ms = now_ms - iat_ms
        clock_ok = (max_seen_ms <= 0) or (now_ms >= max_seen_ms - 120_000)
        if not force_refresh:
            if (
                exp_ms > now_ms
                and -60_000 <= age_ms < self.HEARTBEAT_COALESCE_MS
                and clock_ok
            ):
                if now_ms > max_seen_ms + 60_000:
                    self._advance_max_seen_ms(cached_key, now_ms)
                return self._info_from_token(cached_key, claims, offline=False)

        # Hỗ trợ máy cũ: nếu token trong máy đã cấp cho legacy machine_id,
        # gửi target_mid tương ứng để server khớp đúng bản ghi đã kích hoạt
        claimed_mid = claims.get("machine_id", self._machine_id)
        target_mid = claimed_mid if claimed_mid in (self._machine_id, self._legacy_machine_id) else self._machine_id

        # ---- Try online verification (refreshes the token / TTL) ----
        try:
            extra_payload = {"hwid_v2": self._machine_id} if target_mid == self._legacy_machine_id else None
            resp = requests.post(
                f"{self.API_BASE_URL}/api/license/verify",
                json=self._signed_body(cached_key, extra=extra_payload, machine_id_override=target_mid),
                timeout=(3, 5),
            )
            if resp.status_code >= 500:
                logger.warning("[LicenseManager] Verify HTTP %s; falling back to offline token.", resp.status_code)
            else:
                data = resp.json()
                if isinstance(data, dict):
                    if resp.status_code == 200 and data.get("success"):
                        data_obj = data.get("data") if isinstance(data.get("data"), dict) else {}
                        token = data_obj.get("token", "")
                        new_claims = verify_license_token(token)
                        if not new_claims:
                            return LicenseInfo(
                                status=LicenseStatus.SECURITY_VIOLATION,
                                key=cached_key,
                                raw_data={"error": {"message": "Server response signature invalid."}},
                            )
                        nbad = self._validate_claims(cached_key, new_claims, check_token_exp=True)
                        if nbad:
                            if nbad.status in (LicenseStatus.REVOKED, LicenseStatus.INVALID):
                                self._clear_cache()
                            return nbad
                        new_token_mid = new_claims.get("machine_id", target_mid)
                        try:
                            new_iat_ms = int(new_claims.get("iat") or 0)
                        except (TypeError, ValueError):
                            new_iat_ms = 0
                        updated = self._update_cache_if_key_matches(
                            cached_key,
                            token,
                            machine_id=new_token_mid,
                            max_seen_ms=max(new_iat_ms, int(time.time() * 1000)),
                        )
                        if not updated:
                            logger.info(
                                "[LicenseManager] Skipped stale /verify cache write; cache was cleared or key changed."
                            )
                            return LicenseInfo(status=LicenseStatus.NOT_FOUND)
                        return self._info_from_token(cached_key, new_claims)

                    err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
                    err_code = err_obj.get("code", "")
                    if err_code == "LICENSE_REVOKED":
                        self._clear_cache()
                        return LicenseInfo(status=LicenseStatus.REVOKED, key=cached_key)
                    if err_code == "LICENSE_EXPIRED":
                        return LicenseInfo(
                            status=LicenseStatus.EXPIRED,
                            key=cached_key,
                            expires_at=_dt_from_ms(claims.get("license_expires_at")),
                        )
                    if err_code in ("MACHINE_MISMATCH", "INVALID_KEY", "NOT_ACTIVATED"):
                        self._clear_cache()
                        return LicenseInfo(status=LicenseStatus.INVALID, key=cached_key)
                    # Unknown server error -> fall through to offline check.
        except (requests.RequestException, ValueError) as e:
            logger.warning("[LicenseManager] Verify network/parse error (%s); falling back to offline token.", e)

        # ---- Offline: check anti-clock-rollback and signed token exp ----
        now_ms = int(time.time() * 1000)
        rollback_vs_cache = max_seen_ms > 0 and now_ms < max_seen_ms - 120_000
        rollback_vs_iat = iat_ms > 0 and now_ms < iat_ms - 120_000
        if rollback_vs_cache or rollback_vs_iat:
            logger.warning(
                "[Security] Clock rollback detected while offline (now=%s, max_seen=%s, iat=%s).",
                now_ms,
                max_seen_ms,
                iat_ms,
            )
            return LicenseInfo(
                status=LicenseStatus.EXPIRED,
                key=cached_key,
                token_expires_at=_dt_from_ms(exp_ms),
                raw_data={"error": {"message": "Phát hiện đồng hồ hệ thống bị lùi; cần kết nối internet để xác thực lại."}},
            )

        # Persist advancing offline high-water mark (including when expired)
        # so rolling the OS clock backward afterward cannot resurrect the token.
        if now_ms > max_seen_ms + 60_000:
            self._advance_max_seen_ms(cached_key, now_ms)

        if exp_ms > now_ms:
            return self._info_from_token(cached_key, claims, offline=True)

        return LicenseInfo(
            status=LicenseStatus.EXPIRED,
            key=cached_key,
            token_expires_at=_dt_from_ms(exp_ms),
            raw_data={"error": {"message": "Bản quyền cần kết nối internet để xác thực lại."}},
        )

    def deactivate(self) -> bool:
        cached = self._load_cache()
        if not cached:
            self._clear_cache()
            return True
        cached_key = cached.get("key", "")
        cached_mid = cached.get("machine_id", self._machine_id)
        target_mid = cached_mid if cached_mid in (self._machine_id, self._legacy_machine_id) else self._machine_id
        try:
            resp = requests.post(
                f"{self.API_BASE_URL}/api/license/deactivate",
                json=self._signed_body(cached_key, machine_id_override=target_mid),
                timeout=(3, 5),
            )
            self._clear_cache()
            return resp.status_code == 200
        except requests.RequestException:
            self._clear_cache()
            return True
