"""
Pure-Python auto-update core for EncoMie (ZERO PyQt6 imports).

Security model (fail-closed):
- Manifests are Ed25519-signed offline and verified via ``core.security.verify_update_manifest_token``.
- Strict semantic versioning (``MAJOR.MINOR.PATCH``) with strict anti-downgrade (``candidate > current``).
- Download URLs and EVERY redirect target are validated against HTTPS-only, no userinfo,
  no private/loopback IPs, and a strict host allowlist.
- Downloads stream with hard byte caps and on-the-fly SHA-256 verification.
- Extraction iterates ``ZipInfo`` manually (no ``extractall``), blocking zip-slip, drive/ADS paths,
  symlinks, file-count bombs, and decompression bombs, then verifies ``EncoMie.exe`` SHA-256.
"""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

import requests

from core.app_paths import atomic_write_json, is_frozen_build
from core.security import (
    _UPDATE_PUBLIC_KEY_B64,
    compute_file_sha256,
    verify_update_manifest_token,
)
from core.version import APP_VERSION

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_UPDATE_API_URL = "https://encomie-server.19novemberrr.workers.dev/api/update/latest"

ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
})
ALLOWED_DOWNLOAD_HOST_SUFFIXES = (".githubusercontent.com",)
EXTRA_ALLOWED_HOSTS: tuple[str, ...] = ()

MAX_UPDATE_ZIP_BYTES = 350 * 1024 * 1024
MAX_FFMPEG_ZIP_BYTES = 250 * 1024 * 1024
MAX_UNZIPPED_BYTES = 800 * 1024 * 1024
MAX_ZIP_FILES = 5000
MAX_REDIRECTS = 5

PRESERVE_ENTRIES = (
    "bin",
    "presets",
    "settings.json",
    "selections.json",
    "settings.lock",
    "_update_backup",
)

_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$", re.ASCII)
_FFMPEG_VER_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,2}$", re.ASCII)
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$", re.ASCII)
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$", re.ASCII)
_DOWNLOAD_CHUNK_BYTES = 65536
_EXTRACT_CHUNK_BYTES = 65536
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_VALID_CHECK_STATUSES = frozenset({"up_to_date", "update_available", "error", "not_configured"})


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class UpdateError(Exception):
    """Base error for recoverable update failures (network, I/O, launch)."""


class UpdateSecurityError(UpdateError):
    """Raised when any cryptographic, URL, redirect, size, hash, or zip check fails."""


class UpdateCancelledError(UpdateError):
    """Raised when an in-progress update download is cancelled by the caller."""


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class UpdatePackageInfo:
    url: str
    sha256: str
    size: int
    exe_sha256: str


@dataclass(frozen=True)
class FFmpegPackageInfo:
    version: str
    url: str
    sha256: str
    size: int
    ffmpeg_sha256: str
    ffprobe_sha256: str = ""


@dataclass(frozen=True)
class UpdateManifest:
    version: str
    channel: str
    platform: str
    min_supported_version: str
    mandatory: bool
    published_at: str
    changelog_vi: list[str]
    app_package: UpdatePackageInfo
    raw_token: str
    ffmpeg_package: Optional[FFmpegPackageInfo] = None


@dataclass(frozen=True)
class UpdateCheckResult:
    status: str
    manifest: Optional[UpdateManifest] = None
    error_message: str = ""
    current_version: str = APP_VERSION

    def __post_init__(self) -> None:
        if self.status not in _VALID_CHECK_STATUSES:
            raise ValueError(f"Invalid UpdateCheckResult status: {self.status!r}")


# ---------------------------------------------------------------------------
# Versioning & URL validation
# ---------------------------------------------------------------------------

def parse_semver(v: str) -> tuple[int, int, int]:
    """
    Strict ``MAJOR.MINOR.PATCH`` parser.

    Strips surrounding whitespace and an optional single leading ``v``/``V``.
    Rejects non-numeric, negative, pre-release, or malformed strings.
    """
    if not isinstance(v, str):
        raise ValueError(f"Version must be a string, got {type(v).__name__}")
    match = _SEMVER_RE.match(v.strip())
    if not match:
        raise ValueError(f"Invalid semantic version: {v!r}")
    major, minor, patch = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if major < 0 or minor < 0 or patch < 0:
        raise ValueError(f"Negative semantic version component: {v!r}")
    return (major, minor, patch)


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True strictly when ``parse_semver(candidate) > parse_semver(current)``."""
    return parse_semver(candidate) > parse_semver(current)


def resolve_update_api_url() -> str:
    """
    Resolve the update API endpoint.

    In frozen builds (PyInstaller/Nuitka), ALWAYS returns ``DEFAULT_UPDATE_API_URL``
    and ignores environment variables. In non-frozen dev runs, allows overriding via
    ``ENCOMIE_UPDATE_URL``.
    """
    if is_frozen_build():
        return DEFAULT_UPDATE_API_URL
    env_url = os.environ.get("ENCOMIE_UPDATE_URL", "").strip()
    return env_url if env_url else DEFAULT_UPDATE_API_URL


def _is_forbidden_ip_or_localhost(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_download_url(
    url: str,
    *,
    allow_hosts: Optional[set[str]] = None,
) -> str:
    """
    Validate a download or redirect URL (fail-closed).

    Enforces:
    - ``https`` scheme only
    - no userinfo (``@`` / username / password)
    - no localhost or private/loopback/link-local/reserved IP literals
    - host matches the allowlist (exact ``ALLOWED_DOWNLOAD_HOSTS`` / ``EXTRA_ALLOWED_HOSTS``
      or ``ALLOWED_DOWNLOAD_HOST_SUFFIXES``, or exact match against ``allow_hosts`` in tests)
    """
    if not isinstance(url, str) or not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise UpdateSecurityError("Download URL is empty or contains invalid characters")

    try:
        parsed = urlsplit(url)
        _ = parsed.port  # validates port syntax if present
    except ValueError as exc:
        raise UpdateSecurityError(f"Malformed download URL: {exc}") from exc

    if parsed.scheme.lower() != "https":
        raise UpdateSecurityError(f"Download URL must use https scheme, got {parsed.scheme!r}")

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise UpdateSecurityError("Download URL must not contain userinfo")

    host = (parsed.hostname or "").strip().lower()
    if not host or host.endswith(".") or not _HOSTNAME_RE.match(host):
        raise UpdateSecurityError("Download URL has an empty or invalid host")

    if _is_forbidden_ip_or_localhost(host):
        raise UpdateSecurityError(f"Download URL host is forbidden (local/private IP): {host!r}")

    if allow_hosts is not None:
        normalized_allow = {h.strip().lower() for h in allow_hosts if isinstance(h, str) and h.strip()}
        if host not in normalized_allow:
            raise UpdateSecurityError(f"Download URL host not in allowed test hosts: {host!r}")
    else:
        exact_hosts = ALLOWED_DOWNLOAD_HOSTS | {
            h.strip().lower() for h in EXTRA_ALLOWED_HOSTS if isinstance(h, str) and h.strip()
        }
        suffix_match = any(
            host.endswith(suffix) and len(host) > len(suffix)
            for suffix in ALLOWED_DOWNLOAD_HOST_SUFFIXES
        )
        if host not in exact_hosts and not suffix_match:
            raise UpdateSecurityError(f"Download URL host is not allowlisted: {host!r}")

    return url


# ---------------------------------------------------------------------------
# Manifest verification & update check
# ---------------------------------------------------------------------------

def _validate_sha256_hex(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not _SHA256_HEX_RE.match(value):
        raise UpdateSecurityError(f"Manifest field {field_name!r} must be a 64-char hex SHA-256")
    return value.lower()


def parse_and_verify_manifest(
    token: str,
    current_version: str = APP_VERSION,
    *,
    public_key_b64: Optional[str] = None,
    allow_hosts: Optional[set[str]] = None,
    expected_channel: Optional[str] = None,
) -> UpdateManifest:
    """
    Verify an Ed25519-signed manifest token and validate all schema/security invariants.
    Raises ``UpdateSecurityError`` on any failure.
    """
    payload = verify_update_manifest_token(token, public_key_b64=public_key_b64)
    if payload is None:
        raise UpdateSecurityError("Update manifest signature verification failed")

    schema = payload.get("schema")
    if type(schema) is not int or schema != 1:
        raise UpdateSecurityError(f"Unsupported update manifest schema: {schema!r}")

    if payload.get("app") != "EncoMie":
        raise UpdateSecurityError(f"Unexpected manifest app: {payload.get('app')!r}")

    platform = payload.get("platform")
    if platform != "win64":
        raise UpdateSecurityError(f"Unsupported manifest platform: {platform!r}")

    channel = payload.get("channel")
    if not isinstance(channel, str) or not channel.strip():
        raise UpdateSecurityError("Manifest channel must be a non-empty string")
    channel = channel.strip()
    if expected_channel is not None and channel != expected_channel.strip():
        raise UpdateSecurityError(
            f"Manifest channel mismatch: expected {expected_channel!r}, got {channel!r}"
        )

    version = payload.get("version")
    if not isinstance(version, str):
        raise UpdateSecurityError("Manifest version must be a string")
    try:
        parse_semver(version)
    except ValueError as exc:
        raise UpdateSecurityError(f"Invalid manifest version: {exc}") from exc
    version = version.strip().lstrip("vV")

    min_supported_raw = payload.get("min_supported_version", "0.0.0")
    if min_supported_raw is None or min_supported_raw == "":
        min_supported_version = "0.0.0"
    elif isinstance(min_supported_raw, str):
        try:
            parse_semver(min_supported_raw)
        except ValueError as exc:
            raise UpdateSecurityError(f"Invalid min_supported_version: {exc}") from exc
        min_supported_version = min_supported_raw.strip().lstrip("vV")
    else:
        raise UpdateSecurityError("Manifest min_supported_version must be a string")

    try:
        parse_semver(current_version)
    except ValueError as exc:
        raise UpdateSecurityError(f"Invalid current_version: {exc}") from exc

    published_at = payload.get("published_at", "")
    if not isinstance(published_at, str):
        raise UpdateSecurityError("Manifest published_at must be a string")

    changelog_raw = payload.get("changelog_vi", [])
    if not isinstance(changelog_raw, list) or not all(isinstance(item, str) for item in changelog_raw):
        raise UpdateSecurityError("Manifest changelog_vi must be a list of strings")
    changelog_vi = list(changelog_raw)

    pkg_raw = payload.get("app_package")
    if not isinstance(pkg_raw, dict):
        raise UpdateSecurityError("Manifest app_package must be an object")

    pkg_url = validate_download_url(pkg_raw.get("url", ""), allow_hosts=allow_hosts)
    pkg_sha256 = _validate_sha256_hex(pkg_raw.get("sha256"), "app_package.sha256")
    pkg_exe_sha256 = _validate_sha256_hex(pkg_raw.get("exe_sha256"), "app_package.exe_sha256")

    pkg_size = pkg_raw.get("size")
    if type(pkg_size) is not int or pkg_size <= 0 or pkg_size > MAX_UPDATE_ZIP_BYTES:
        raise UpdateSecurityError(
            f"Manifest app_package.size out of bounds: {pkg_size!r} (max {MAX_UPDATE_ZIP_BYTES})"
        )

    ffmpeg_pkg: Optional[FFmpegPackageInfo] = None
    ff_raw = payload.get("ffmpeg_package")
    if ff_raw is not None:
        if not isinstance(ff_raw, dict):
            raise UpdateSecurityError("Manifest ffmpeg_package must be an object")
        ff_ver = ff_raw.get("version")
        if type(ff_ver) is not str or not _FFMPEG_VER_RE.match(ff_ver.strip()):
            raise UpdateSecurityError(f"Manifest ffmpeg_package.version invalid: {ff_ver!r}")
        ff_url = validate_download_url(ff_raw.get("url", ""), allow_hosts=allow_hosts)
        ff_sha256 = _validate_sha256_hex(ff_raw.get("sha256"), "ffmpeg_package.sha256")
        ff_exe_sha256 = _validate_sha256_hex(ff_raw.get("ffmpeg_sha256"), "ffmpeg_package.ffmpeg_sha256")
        ff_probe_raw = ff_raw.get("ffprobe_sha256", "")
        if type(ff_probe_raw) is not str:
            raise UpdateSecurityError("Manifest ffmpeg_package.ffprobe_sha256 must be a string")
        ff_probe_sha256 = (
            _validate_sha256_hex(ff_probe_raw, "ffmpeg_package.ffprobe_sha256")
            if ff_probe_raw
            else ""
        )
        ff_size = ff_raw.get("size")
        if type(ff_size) is not int or ff_size <= 0 or ff_size > MAX_FFMPEG_ZIP_BYTES:
            raise UpdateSecurityError(
                f"Manifest ffmpeg_package.size out of bounds: {ff_size!r} (max {MAX_FFMPEG_ZIP_BYTES})"
            )
        ffmpeg_pkg = FFmpegPackageInfo(
            version=ff_ver.strip(),
            url=ff_url,
            sha256=ff_sha256,
            size=ff_size,
            ffmpeg_sha256=ff_exe_sha256,
            ffprobe_sha256=ff_probe_sha256,
        )

    mandatory = bool(payload.get("mandatory", False)) or is_newer_version(
        min_supported_version, current_version
    )

    return UpdateManifest(
        version=version,
        channel=channel,
        platform=platform,
        min_supported_version=min_supported_version,
        mandatory=mandatory,
        published_at=published_at,
        changelog_vi=changelog_vi,
        app_package=UpdatePackageInfo(
            url=pkg_url,
            sha256=pkg_sha256,
            size=pkg_size,
            exe_sha256=pkg_exe_sha256,
        ),
        raw_token=token,
        ffmpeg_package=ffmpeg_pkg,
    )


def check_for_update(
    current_version: str = APP_VERSION,
    *,
    channel: str = "stable",
    timeout_s: float = 10.0,
    api_url: Optional[str] = None,
    public_key_b64: Optional[str] = None,
    allow_hosts: Optional[set[str]] = None,
) -> UpdateCheckResult:
    """
    Query the update server, verify the signed manifest, and enforce strict anti-downgrade.
    """
    effective_key = (_UPDATE_PUBLIC_KEY_B64 if public_key_b64 is None else public_key_b64)
    if not isinstance(effective_key, str) or not effective_key.strip():
        return UpdateCheckResult(
            status="not_configured",
            manifest=None,
            error_message="Update public key is not configured.",
            current_version=current_version,
        )

    endpoint = api_url or resolve_update_api_url()
    try:
        resp = requests.get(
            endpoint,
            params={"channel": channel},
            timeout=timeout_s,
            headers={
                "Accept": "application/json",
                "User-Agent": f"EncoMie/{current_version}",
            },
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("[updater] Update check failed: %s", exc)
        return UpdateCheckResult(
            status="error",
            manifest=None,
            error_message=str(exc),
            current_version=current_version,
        )

    if not isinstance(data, dict):
        return UpdateCheckResult(
            status="error",
            manifest=None,
            error_message="Invalid update API response format.",
            current_version=current_version,
        )

    if data.get("success") is False:
        err_obj = data.get("error")
        err_msg = (
            err_obj.get("message")
            if isinstance(err_obj, dict) and isinstance(err_obj.get("message"), str)
            else "Update API returned an error."
        )
        return UpdateCheckResult(
            status="error",
            manifest=None,
            error_message=err_msg,
            current_version=current_version,
        )

    inner = data.get("data")
    token = inner.get("manifest_token") if isinstance(inner, dict) else data.get("manifest_token")
    if not isinstance(token, str) or not token.strip():
        return UpdateCheckResult(
            status="error",
            manifest=None,
            error_message="Update API response missing manifest_token.",
            current_version=current_version,
        )

    try:
        manifest = parse_and_verify_manifest(
            token.strip(),
            current_version=current_version,
            public_key_b64=effective_key,
            allow_hosts=allow_hosts,
            expected_channel=channel,
        )
    except UpdateError as exc:
        logger.warning("[updater] Manifest verification failed: %s", exc)
        return UpdateCheckResult(
            status="error",
            manifest=None,
            error_message=str(exc),
            current_version=current_version,
        )

    if is_newer_version(manifest.version, current_version):
        return UpdateCheckResult(
            status="update_available",
            manifest=manifest,
            error_message="",
            current_version=current_version,
        )

    return UpdateCheckResult(
        status="up_to_date",
        manifest=manifest,
        error_message="",
        current_version=current_version,
    )


# ---------------------------------------------------------------------------
# Paths, download, extraction, and handoff
# ---------------------------------------------------------------------------

def updates_root_dir() -> Path:
    """
    Return the dedicated per-user updates workspace:
    ``%LOCALAPPDATA%\\EncoMie\\updates`` on Windows (never ``%TEMP%``).
    """
    if sys.platform.startswith("win"):
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        root = base / "EncoMie" / "updates"
    else:
        root = Path.home() / ".local" / "share" / "encomie" / "updates"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_unlink(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def download_verified_zip(
    url: str,
    dest_path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    max_size_cap: int = MAX_UPDATE_ZIP_BYTES,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    allow_hosts: Optional[set[str]] = None,
    timeout_s: float = 30.0,
) -> Path:
    """
    Download a verified zip archive with manual redirect validation, strict byte caps,
    and on-the-fly SHA-256 verification. Deletes partial files on any failure/cancel.
    """
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")

    expected_sha256 = _validate_sha256_hex(expected_sha256, "expected_sha256")
    if type(expected_size) is not int or expected_size <= 0 or expected_size > max_size_cap:
        raise UpdateSecurityError(f"Expected download size out of bounds: {expected_size}")
    max_bytes = min(expected_size, max_size_cap)

    current_url = validate_download_url(url, allow_hosts=allow_hosts)
    resp = None

    try:
        for redirect_count in range(MAX_REDIRECTS + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise UpdateCancelledError("Update download cancelled")

            try:
                resp = requests.get(
                    current_url,
                    stream=True,
                    allow_redirects=False,
                    timeout=timeout_s,
                    headers={"User-Agent": f"EncoMie/{APP_VERSION}"},
                )
            except requests.RequestException as exc:
                raise UpdateError(f"Network error downloading update: {exc}") from exc

            if resp.status_code in _REDIRECT_STATUSES:
                location = resp.headers.get("Location")
                if hasattr(resp, "close"):
                    resp.close()
                resp = None
                if redirect_count >= MAX_REDIRECTS:
                    raise UpdateSecurityError(f"Too many redirects (>{MAX_REDIRECTS})")
                if not location:
                    raise UpdateSecurityError("Redirect response missing Location header")
                next_url = urljoin(current_url, location.strip())
                current_url = validate_download_url(next_url, allow_hosts=allow_hosts)
                continue
            break

        if resp is None:
            raise UpdateSecurityError(f"Too many redirects (>{MAX_REDIRECTS})")

        if resp.status_code != 200:
            raise UpdateError(f"Unexpected HTTP {resp.status_code} while downloading update")

        content_length = resp.headers.get("Content-Length")
        if content_length is not None:
            try:
                declared_len = int(content_length)
            except ValueError as exc:
                raise UpdateSecurityError(f"Invalid Content-Length header: {content_length!r}") from exc
            if declared_len > max_bytes:
                raise UpdateSecurityError(
                    f"Declared Content-Length {declared_len} exceeds limit {max_bytes}"
                )

        hasher = hashlib.sha256()
        downloaded = 0

        try:
            with open(part_path, "wb") as out_f:
                for chunk in resp.iter_content(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateCancelledError("Update download cancelled")
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise UpdateSecurityError(
                            f"Download exceeded maximum allowed size ({max_bytes} bytes)"
                        )
                    hasher.update(chunk)
                    out_f.write(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, expected_size)
                out_f.flush()
                os.fsync(out_f.fileno())
        except requests.RequestException as exc:
            raise UpdateError(f"Network error during download stream: {exc}") from exc

        if downloaded != expected_size:
            raise UpdateSecurityError(
                f"Downloaded size mismatch: got {downloaded} bytes, expected {expected_size}"
            )

        actual_sha256 = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            raise UpdateSecurityError("Downloaded zip SHA-256 mismatch")

        os.replace(part_path, dest_path)
        return dest_path
    except Exception:
        _safe_unlink(part_path)
        _safe_unlink(dest_path)
        raise
    finally:
        if resp is not None and hasattr(resp, "close"):
            try:
                resp.close()
            except Exception:
                pass


def download_update_zip(
    manifest: UpdateManifest,
    dest_path: Path,
    *,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    allow_hosts: Optional[set[str]] = None,
    timeout_s: float = 30.0,
) -> Path:
    """Download an app update zip using the verified streaming helper."""
    return download_verified_zip(
        manifest.app_package.url,
        dest_path,
        expected_sha256=manifest.app_package.sha256,
        expected_size=manifest.app_package.size,
        max_size_cap=MAX_UPDATE_ZIP_BYTES,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        allow_hosts=allow_hosts,
        timeout_s=timeout_s,
    )


def _validate_zip_entry_parts(info: zipfile.ZipInfo) -> tuple[list[str], bool]:
    """
    Validate a single ``ZipInfo`` entry for symlinks, traversal, drive/ADS paths,
    and null bytes. Returns ``(normalized_parts, is_dir)``.
    """
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == 0o120000:
        raise UpdateSecurityError(f"Zip archive contains forbidden symlink: {info.filename!r}")

    raw_name = info.filename
    if not raw_name or "\x00" in raw_name:
        raise UpdateSecurityError(f"Zip archive contains invalid entry name: {raw_name!r}")

    if ":" in raw_name:
        raise UpdateSecurityError(f"Zip entry contains forbidden colon/drive/ADS: {raw_name!r}")

    if raw_name.startswith(("/", "\\")):
        raise UpdateSecurityError(f"Zip entry has absolute path: {raw_name!r}")

    is_dir = info.is_dir() or raw_name.endswith(("/", "\\"))
    normalized = raw_name.replace("\\", "/")
    raw_segments = normalized.split("/")

    parts: list[str] = []
    for seg in raw_segments:
        if seg == "":
            continue
        if seg in (".", ".."):
            raise UpdateSecurityError(f"Zip entry contains path traversal segment: {raw_name!r}")
        parts.append(seg)

    if not parts:
        raise UpdateSecurityError(f"Zip entry resolves to empty path: {raw_name!r}")

    return parts, is_dir


def _detect_common_wrapper_dir(entries: list[tuple[zipfile.ZipInfo, list[str], bool]]) -> Optional[str]:
    """
    Detect if all entries live inside a single common top-level wrapper folder
    (e.g., ``EncoMie/EncoMie.exe``), and return that folder name if safe to strip.
    """
    if not entries:
        return None
    top_names = {parts[0] for _, parts, _ in entries}
    if len(top_names) != 1:
        return None
    candidate = next(iter(top_names))
    # Do not strip if a non-directory file sits directly at root as the sole entry.
    for _, parts, is_dir in entries:
        if len(parts) == 1 and not is_dir:
            return None
    return candidate


def safe_extract_zip(
    zip_path: Path,
    staging_dir: Path,
    *,
    expected_exe_sha256: str = "",
    exe_name: str = "EncoMie.exe",
    require_exe: bool = True,
    cancel_event: Optional[threading.Event] = None,
) -> Path:
    """
    Safely extract ``zip_path`` into a clean ``staging_dir`` without ``extractall()``.

    Blocks symlinks, path traversal, absolute/drive/ADS paths, file-count bombs,
    and decompression bombs (counting actual bytes read), strips a single common
    top-level wrapper directory if present, and verifies ``exe_name`` SHA-256.
    """
    zip_path = Path(zip_path)
    staging_dir = Path(staging_dir)

    if expected_exe_sha256:
        expected_exe_sha256 = _validate_sha256_hex(expected_exe_sha256, "expected_exe_sha256")

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    staging_root = staging_dir.resolve()

    try:
        try:
            zf_ctx = zipfile.ZipFile(zip_path, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise UpdateSecurityError(f"Invalid or unreadable update zip: {exc}") from exc

        with zf_ctx as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_FILES:
                raise UpdateSecurityError(
                    f"Zip archive contains too many entries ({len(infos)} > {MAX_ZIP_FILES})"
                )

            validated: list[tuple[zipfile.ZipInfo, list[str], bool]] = []
            for info in infos:
                parts, is_dir = _validate_zip_entry_parts(info)
                validated.append((info, parts, is_dir))

            strip_prefix = _detect_common_wrapper_dir(validated)

            total_bytes = 0
            extracted_files = 0

            for info, parts, is_dir in validated:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelledError("Update extraction cancelled")
                rel_parts = parts[1:] if (strip_prefix and parts[0] == strip_prefix) else parts
                if not rel_parts:
                    continue

                target = staging_root.joinpath(*rel_parts)
                resolved_target = target.resolve()
                if not resolved_target.is_relative_to(staging_root):
                    raise UpdateSecurityError(f"Zip entry escapes staging directory: {info.filename!r}")

                if is_dir:
                    resolved_target.mkdir(parents=True, exist_ok=True)
                    continue

                extracted_files += 1
                if extracted_files > MAX_ZIP_FILES:
                    raise UpdateSecurityError(f"Zip exceeds maximum file count ({MAX_ZIP_FILES})")

                resolved_target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, open(resolved_target, "wb") as dst_f:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise UpdateCancelledError("Update extraction cancelled")
                        chunk = src_f.read(_EXTRACT_CHUNK_BYTES)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > MAX_UNZIPPED_BYTES:
                            raise UpdateSecurityError(
                                f"Zip exceeds maximum uncompressed size ({MAX_UNZIPPED_BYTES} bytes)"
                            )
                        dst_f.write(chunk)

        if require_exe:
            exe_path = (staging_root / exe_name).resolve()
            if not exe_path.is_relative_to(staging_root) or not exe_path.is_file():
                raise UpdateSecurityError(f"Extracted update is missing {exe_name!r}")

            if expected_exe_sha256:
                actual_exe_sha = compute_file_sha256(exe_path).lower()
                if not hmac.compare_digest(actual_exe_sha, expected_exe_sha256):
                    raise UpdateSecurityError(f"Extracted {exe_name!r} SHA-256 mismatch")

        return staging_root
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def get_install_dir() -> Path:
    """Return the EncoMie installation directory (exe folder when frozen, repo root in dev)."""
    if is_frozen_build():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_install_dir_writable(install_dir: Optional[Path] = None) -> bool:
    """Test write access to ``install_dir`` by creating and removing a temporary probe file."""
    target = Path(install_dir) if install_dir is not None else get_install_dir()
    probe_name: Optional[str] = None
    try:
        if not target.is_dir():
            return False
        fd, probe_name = tempfile.mkstemp(
            prefix=".encomie_update_probe_",
            suffix=".tmp",
            dir=str(target),
        )
        os.close(fd)
        return True
    except OSError:
        return False
    finally:
        if probe_name:
            try:
                os.unlink(probe_name)
            except OSError:
                pass


def prepare_and_launch_updater(
    manifest: UpdateManifest,
    staging_dir: Path,
    *,
    install_dir: Optional[Path] = None,
    current_version: str = APP_VERSION,
    elevate: bool = False,
) -> Path:
    """
    Copy ``EncomieUpdater.exe`` to ``updates_root_dir()/runner/``, atomically write
    ``plan.json``, and spawn the detached updater helper. Returns the path to ``plan.json``.
    """
    install_root = Path(install_dir).resolve() if install_dir is not None else get_install_dir()
    staging_root = Path(staging_dir).resolve()

    updater_src = install_root / "EncomieUpdater.exe"
    if not updater_src.is_file():
        raise UpdateError(f"Updater helper binary not found: {updater_src}")

    root = updates_root_dir()
    runner_dir = root / "runner"
    runner_dir.mkdir(parents=True, exist_ok=True)
    runner_exe = runner_dir / "EncomieUpdater.exe"
    try:
        shutil.copy2(updater_src, runner_exe)
    except OSError as exc:
        raise UpdateError(f"Failed to stage EncomieUpdater.exe: {exc}") from exc

    plan_path = root / "plan.json"
    backup_dir = install_root / "_update_backup"
    log_path = root / "updater.log"

    plan = {
        "schema": 1,
        "pid": os.getpid(),
        "old_version": current_version,
        "new_version": manifest.version,
        "install_dir": str(install_root),
        "staging_dir": str(staging_root),
        "backup_dir": str(backup_dir),
        "exe_name": "EncoMie.exe",
        "expected_exe_sha256": manifest.app_package.exe_sha256.lower(),
        "preserve": list(PRESERVE_ENTRIES),
        "log_path": str(log_path),
    }
    atomic_write_json(plan_path, plan)

    args = ["--plan", str(plan_path)]
    if elevate and sys.platform.startswith("win"):
        params = subprocess.list2cmdline(args)
        shell_exec = ctypes.windll.shell32.ShellExecuteW
        shell_exec.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        shell_exec.restype = ctypes.c_void_p
        rc = shell_exec(
            None,
            "runas",
            str(runner_exe),
            params,
            str(runner_dir),
            0,  # SW_HIDE
        )
        if int(rc or 0) <= 32:
            raise UpdateError(f"Failed to launch elevated updater (ShellExecuteW={rc})")
    else:
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
        try:
            subprocess.Popen(
                [str(runner_exe), *args],
                shell=False,
                cwd=str(runner_dir),
                close_fds=True,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise UpdateError(f"Failed to launch EncomieUpdater.exe: {exc}") from exc

    return plan_path


def cleanup_post_update_artifacts(install_dir: Optional[Path] = None) -> None:
    """
    Best-effort removal of ``_update_backup`` in ``install_dir`` and old
    ``staging_*`` / ``*.zip`` / ``*.zip.part`` artifacts in ``updates_root_dir()``.
    """
    try:
        install_root = Path(install_dir).resolve() if install_dir is not None else get_install_dir()
        backup_dir = install_root / "_update_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception as exc:
        logger.warning("[updater] Failed to clean _update_backup: %s", exc)

    try:
        root = updates_root_dir()
        for entry in root.iterdir():
            try:
                if entry.is_dir() and entry.name.startswith("staging_"):
                    shutil.rmtree(entry, ignore_errors=True)
                elif entry.is_file() and (
                    entry.name.endswith(".zip") or entry.name.endswith(".zip.part")
                ):
                    entry.unlink()
            except OSError as exc:
                logger.warning("[updater] Failed to clean artifact %s: %s", entry, exc)
    except Exception as exc:
        logger.warning("[updater] Failed to scan updates_root_dir for cleanup: %s", exc)
