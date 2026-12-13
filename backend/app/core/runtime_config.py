"""
LLM settings saved from the UI (POST /settings/llm).

Stored as JSON in CONFIG_DIR (bind-mounted outside the container, shared by the API and
the worker), so the choice survives restarts and needs no .env edit. When present, it
overrides the matching .env values. Reads are cached by file mtime, so a key saved
through the API is picked up by the worker on its next job without a restart.

Shape: {"provider": "openai", "keys": {"openai": "enc:v1:..."}, "models": {"openai": "..."}}

API keys are encrypted at rest with Fernet (AES-128-CBC + HMAC-SHA256). The encryption key
comes from CONFIG_ENCRYPTION_KEY (falls back to JWT_SECRET) and is never written to the
config volume, so a copy of the volume alone does not reveal the API keys. A file written
by an older version with plain keys is re-encrypted the first time it is read.
"""
import base64
import hashlib
import json
import logging
import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: tuple[str, float, dict] | None = None     # (path, mtime, data with decrypted keys)
_PREFIX = "enc:v1:"
# Only used when neither variable is set (local development); production requires
# CONFIG_ENCRYPTION_KEY (see Settings).
_DEV_SECRET = "docintel-development-config-key"


def _path() -> Path:
    return Path(os.environ.get("CONFIG_DIR", "/data/config")) / "llm.json"


def _fernet() -> Fernet:
    secret = (os.environ.get("CONFIG_ENCRYPTION_KEY") or os.environ.get("JWT_SECRET")
              or _DEV_SECRET)
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def encrypt(value: str) -> str:
    return _PREFIX + _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str | None:
    """Plain text (older files) is returned as is; a token that does not decrypt gives None."""
    if not value.startswith(_PREFIX):
        return value
    try:
        return _fernet().decrypt(value[len(_PREFIX):].encode()).decode()
    except InvalidToken:
        return None


def _read_file(p: Path) -> dict:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_file(p: Path, data: dict) -> None:
    """Write ``data`` (plain keys) with the keys encrypted, atomically, owner-only."""
    stored = dict(data)
    stored["keys"] = {k: encrypt(v) for k, v in (data.get("keys") or {}).items() if v}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(stored), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def load() -> dict:
    global _cache
    p = _path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    with _lock:
        if _cache and _cache[0] == str(p) and _cache[1] == mtime:
            return _cache[2]
        data = _read_file(p)
        raw_keys = data.get("keys") or {}
        keys = {}
        for name, value in raw_keys.items():
            plain = decrypt(value) if isinstance(value, str) else None
            if plain is None:
                logger.warning("Saved %s API key cannot be decrypted (encryption key changed?); "
                               "enter it again in AI settings.", name)
            else:
                keys[name] = plain
        data["keys"] = keys
        if any(isinstance(v, str) and not v.startswith(_PREFIX) for v in raw_keys.values()):
            try:
                _write_file(p, data)                 # upgrade a plain-text file in place
                mtime = p.stat().st_mtime
            except OSError as exc:
                logger.warning("Could not re-encrypt %s: %r", p, exc)
        _cache = (str(p), mtime, data)
        return data


def save(provider: str, model: str, api_key: str | None) -> None:
    """Persist the choice; ``api_key=None`` keeps the key already stored for the provider."""
    global _cache
    data = dict(load())
    keys = dict(data.get("keys") or {})
    models = dict(data.get("models") or {})
    if api_key:
        keys[provider] = api_key
    models[provider] = model
    _write_file(_path(), {"provider": provider, "keys": keys, "models": models})
    with _lock:
        _cache = None


def clear() -> None:
    global _cache
    try:
        _path().unlink()
    except OSError:
        pass
    with _lock:
        _cache = None
