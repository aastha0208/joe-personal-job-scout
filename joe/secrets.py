"""Secrets live in the operating system's credential store, not in files (SECURITY.md, D018).

On Windows that's Credential Manager; on macOS the Keychain; on Linux the Secret Service.
Project folders are often synced (OneDrive, Dropbox, iCloud), so a key in `.env` or a token in
`data/private/` can end up in the cloud. The credential store doesn't sync.

Lookup order for each secret: environment variable → credential store. `.env` files are no
longer read.
"""
from __future__ import annotations

import getpass
import os

SERVICE = "job-opportunity-evaluator"
ANTHROPIC_KEY = "ANTHROPIC_API_KEY"
WORKSPACE_ID = "ANTHROPIC_WORKSPACE_ID"  # only needed for organization-scoped keys
GMAIL_TOKEN = "GMAIL_TOKEN"
GMAIL_CLIENT = "GMAIL_CLIENT_SECRET"


def _keyring():
    import keyring

    return keyring


def get_secret(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    try:
        return _keyring().get_password(SERVICE, name)
    except Exception:
        return None


def set_secret(name: str, value: str) -> None:
    _keyring().set_password(SERVICE, name, value)


def delete_secret(name: str) -> None:
    try:
        _keyring().delete_password(SERVICE, name)
    except Exception:
        pass


def prompt_and_store_api_key() -> None:
    key = getpass.getpass("Paste your Anthropic API key (input is hidden), then press Enter: ").strip()
    key = "".join(key.split())  # drop any spaces or line breaks a paste may add
    if not key.startswith("sk-ant-"):
        raise SystemExit("That doesn't look like an Anthropic key (keys start with sk-ant-). Nothing saved.")
    set_secret(ANTHROPIC_KEY, key)
    print(f"Saved key {key[:10]}…{key[-4:]} ({len(key)} characters).")
    print("Saved to your system's credential store (Windows: Credential Manager → Windows Credentials → "
          f"'{SERVICE}'). It is not written to any file.")


def describe_key() -> dict:
    """Where the API key comes from and a safe fingerprint (never the key itself)."""
    if os.environ.get(ANTHROPIC_KEY):
        source, key = "environment variable ANTHROPIC_API_KEY (overrides Credential Manager)", os.environ[ANTHROPIC_KEY]
    else:
        try:
            key = _keyring().get_password(SERVICE, ANTHROPIC_KEY)
        except Exception:
            key = None
        source = "system credential store" if key else None
    if not key:
        return {"source": None}
    clean = key.strip()
    return {
        "source": source,
        "length": len(key),
        "fingerprint": f"{clean[:10]}…{clean[-4:]}",
        "whitespace": key != clean,
        "kind": key_kind(clean),
        "looks_valid": clean.startswith("sk-ant-") and len(clean) > 80 and " " not in clean,
    }


def key_kind(key: str) -> str:
    return "legacy workspace key" if key.startswith("sk-ant-api") else "personal or service-account key"


def client_kwargs(key: str) -> dict:
    """Arguments for anthropic.Anthropic(...). The SDK sends the key as Authorization: Bearer.
    Organization-scoped keys must also name a workspace on every request."""
    kw: dict = {"api_key": key.strip()}
    ws = get_secret(WORKSPACE_ID)
    if ws:
        kw["default_headers"] = {"anthropic-workspace-id": ws.strip()}
    return kw
