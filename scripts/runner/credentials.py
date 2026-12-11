"""Secure local credential management for optional official Elsevier & Wiley TDM APIs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def default_credentials_path() -> Path:
    """Return per-user credentials path strictly outside any Git workspace."""
    override = (os.environ.get("CAMPUS_DL_CREDENTIALS_FILE") or "").strip()
    if override:
        return Path(override)
    return Path.home() / ".campus_paper_downloader" / "credentials.json"


def mask_secret(value: str) -> str:
    """Return a safe masked preview of an API key/token without leaking its body."""
    s = (value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}****{s[-4:]}"


def load_tdm_credentials(cred_path: Path | None = None) -> dict[str, str]:
    """Load TDM credentials from local JSON file with environment variable overrides."""
    path = cred_path or default_credentials_path()
    stored: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                stored = raw
        except Exception:
            stored = {}

    return {
        "elsevier_api_key": (
            os.environ.get("ELSEVIER_API_KEY") or str(stored.get("elsevier_api_key") or "")
        ).strip(),
        "elsevier_insttoken": (
            os.environ.get("ELSEVIER_INSTTOKEN") or str(stored.get("elsevier_insttoken") or "")
        ).strip(),
        "wiley_tdm_token": (
            os.environ.get("WILEY_TDM_TOKEN") or str(stored.get("wiley_tdm_token") or "")
        ).strip(),
    }


def save_tdm_credentials(
    elsevier_api_key: str | None = None,
    elsevier_insttoken: str | None = None,
    wiley_tdm_token: str | None = None,
    cred_path: Path | None = None,
) -> Path:
    """Persist updated TDM credentials outside any repository with restrictive permissions."""
    path = cred_path or default_credentials_path()
    existing: dict[str, str] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = {str(k): str(v) for k, v in raw.items() if v is not None}
        except Exception:
            existing = {}

    if elsevier_api_key is not None:
        existing["elsevier_api_key"] = elsevier_api_key.strip()
    if elsevier_insttoken is not None:
        existing["elsevier_insttoken"] = elsevier_insttoken.strip()
    if wiley_tdm_token is not None:
        existing["wiley_tdm_token"] = wiley_tdm_token.strip()

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def tdm_status_summary(cred_path: Path | None = None) -> dict[str, Any]:
    creds = load_tdm_credentials(cred_path=cred_path)
    return {
        "credentials_path": str(cred_path or default_credentials_path()),
        "elsevier_tdm_configured": bool(creds["elsevier_api_key"]),
        "elsevier_api_key_masked": mask_secret(creds["elsevier_api_key"]),
        "elsevier_insttoken_configured": bool(creds["elsevier_insttoken"]),
        "wiley_tdm_configured": bool(creds["wiley_tdm_token"]),
        "wiley_tdm_token_masked": mask_secret(creds["wiley_tdm_token"]),
    }
