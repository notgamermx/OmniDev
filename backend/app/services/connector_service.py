"""User-managed provider and command connectors, stored outside source control."""

import json
import logging
import os
import tempfile
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit
from cryptography.fernet import Fernet, InvalidToken
from app.core.config import ROOT_DIR

logger = logging.getLogger(__name__)

CONNECTOR_HOME = ROOT_DIR / "connectors"
_lock = RLock()


def _default_store() -> dict:
    return {"providers": {}, "harnesses": {}, "routing": {}}


def _cipher() -> Fernet:
    CONNECTOR_HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = CONNECTOR_HOME / "secret.key"
    try:
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as stream:
            stream.write(Fernet.generate_key())
    return Fernet(key.read_bytes().strip())


def load_connectors() -> dict:
    with _lock:
        path = CONNECTOR_HOME / "connections.enc"
        if not path.exists():
            return _default_store()
        try:
            raw = _cipher().decrypt(path.read_bytes())
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                raise ValueError("Invalid connector store root")
            result = _default_store()
            for k, v in loaded.items():
                if isinstance(v, dict):
                    result[k] = v
            return result
        except (InvalidToken, ValueError, OSError) as exc:
            logger.error("Could not decrypt or parse %s (%s); returning empty connector store", path, type(exc).__name__)
            return _default_store()


def public_connector(value: dict) -> dict:
    return {
        **{k: v for k, v in value.items() if k != "api_key"},
        "has_api_key": bool(value.get("api_key")),
    }


def _same_origin(url_a: str, url_b: str) -> bool:
    if not url_a and not url_b:
        return True
    if not url_a or not url_b:
        return False
    parsed_a = urlsplit(url_a)
    parsed_b = urlsplit(url_b)
    return (
        parsed_a.scheme.lower() == parsed_b.scheme.lower()
        and parsed_a.netloc.lower() == parsed_b.netloc.lower()
    )


def save_connector(kind: str, name: str, value: dict) -> dict:
    with _lock:
        data = load_connectors()
        previous = data.setdefault(kind, {}).get(name, {})
        if kind == "providers":
            if isinstance(value.get("api_key"), str):
                value["api_key"] = value["api_key"].strip()
            # Empty password leaves the saved secret intact ONLY when base_url origin did not change.
            if not value.get("api_key"):
                old_url = previous.get("base_url", "")
                new_url = value.get("base_url", "")
                if _same_origin(old_url, new_url):
                    value["api_key"] = previous.get("api_key", "")
                else:
                    value["api_key"] = ""
        data[kind][name] = value
        _write(data)
        if kind == "providers":
            try:
                from app.services.model_router import clear_provider_cooldowns

                clear_provider_cooldowns(name)
            except Exception:
                pass
        return public_connector(value)


def delete_connector(kind: str, name: str) -> bool:
    with _lock:
        data = load_connectors()
        bucket = data.get(kind)
        if not isinstance(bucket, dict) or name not in bucket:
            return False
        del bucket[name]
        _write(data)
        if kind == "providers":
            try:
                from app.services.model_router import clear_provider_cooldowns

                clear_provider_cooldowns(name)
            except Exception:
                pass
        return True


def _write(data: dict) -> None:
    cipher = _cipher()
    CONNECTOR_HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = CONNECTOR_HOME / "connections.enc"
    fd, temp_name = tempfile.mkstemp(dir=CONNECTOR_HOME, prefix=".connections-", suffix=".tmp")
    try:
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as stream:
            stream.write(cipher.encrypt(json.dumps(data).encode("utf-8")))
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)
