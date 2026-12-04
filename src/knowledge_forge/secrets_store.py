"""Credential storage & resolution outside .kb/ (spec 4.2, 7 #5)."""

from __future__ import annotations

import os
from typing import Any

from knowledge_forge.core import jsonio
from knowledge_forge.daemon import restrict_file_to_current_user
from knowledge_forge.hardware import user_home_dir

SERVICE_NAME = "knowledge-forge"


def _creds_path():
    return user_home_dir() / "credentials.json"


def store_secret(ref_name: str, secret_value: str) -> str:
    """Store secret in OS keyring if functional, falling back to ~/.knowledge-forge/credentials.json."""
    # Allow tests / headless environments to force file store cleanly via env var
    if os.environ.get("KB_DISABLE_KEYRING") != "1":
        try:
            import keyring

            keyring.set_password(SERVICE_NAME, ref_name, secret_value)
            probe = keyring.get_password(SERVICE_NAME, ref_name)
            if probe == secret_value:
                return "os_keyring"
        except Exception:
            pass

    p = _creds_path()
    data: dict[str, Any] = jsonio.read_json(p, {}) or {}
    data[ref_name] = secret_value
    jsonio.write_json(p, data, add_schema=False)
    restrict_file_to_current_user(p)
    return "credentials_file"


def resolve_secret(ref_name: str | None) -> str | None:
    """Resolve api_key_ref from environment variable, OS keyring, or ~/.knowledge-forge/credentials.json."""
    if not ref_name:
        return None
    ref = ref_name.strip()
    if not ref:
        return None
    env_val = os.environ.get(ref)
    if env_val:
        return env_val
    if os.environ.get("KB_DISABLE_KEYRING") != "1":
        try:
            import keyring

            kr_val = keyring.get_password(SERVICE_NAME, ref)
            if kr_val:
                return kr_val
        except Exception:
            pass
    data = jsonio.read_json(_creds_path(), {}) or {}
    val = data.get(ref)
    return str(val) if val else None
