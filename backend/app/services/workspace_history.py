"""Local workspace snapshots and reviewable file diffs.

Snapshots are stored inside the workspace in .omnidev/history. Symlinks and
generated/dependency directories are deliberately excluded.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

EXCLUDED = {".git", ".omnidev", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 25_000_000
MAX_SNAPSHOTS = 30


def _safe_root(root: str | Path) -> Path:
    path = Path(root).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise ValueError("Workspace root must be an existing directory")
    return path


def _snapshot_dir(root: Path) -> Path:
    directory = root / ".omnidev" / "history" / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while chunk := stream.read(65536):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _walk_workspace(root: Path):
    """Yield (path, raw_bytes_or_None, sha256, size) for every regular file.

    Files exceeding MAX_FILE_BYTES or pushing total stored content above
    MAX_TOTAL_BYTES still yield their sha256 and size with raw_bytes=None so
    compare_snapshot and restore_snapshot never mistake an omitted pre-existing
    file for a newly added file.
    """
    stored_total = 0
    for current, dirs, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(
            name for name in dirs
            if name not in EXCLUDED and not (current_path / name).is_symlink()
        )
        for name in sorted(names):
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
                if size <= MAX_FILE_BYTES and stored_total + size <= MAX_TOTAL_BYTES:
                    raw = path.read_bytes()
                    if len(raw) <= MAX_FILE_BYTES and stored_total + len(raw) <= MAX_TOTAL_BYTES:
                        stored_total += len(raw)
                        yield path, raw, hashlib.sha256(raw).hexdigest(), len(raw)
                        continue
                sha, actual_size = _hash_file(path)
                yield path, None, sha, actual_size
            except OSError:
                continue


def _prune_snapshots(directory: Path, limit: int = MAX_SNAPSHOTS) -> None:
    if limit <= 0:
        return
    try:
        entries = sorted(
            directory.glob("*.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for stale in entries[limit:]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            continue


def create_snapshot(root: str | Path, name: str = "Workspace snapshot") -> dict:
    base = _safe_root(root)
    files = {}
    stored_bytes = 0
    for path, raw, sha, size in _walk_workspace(base):
        relative = path.relative_to(base).as_posix()
        if raw is not None:
            files[relative] = {
                "sha256": sha,
                "content": base64.b64encode(raw).decode("ascii"),
                "size": size,
            }
            stored_bytes += size
        else:
            files[relative] = {
                "sha256": sha,
                "content": None,
                "omitted_content": True,
                "size": size,
            }
    snapshot_id = uuid.uuid4().hex
    record = {
        "id": snapshot_id,
        "name": (name or "Workspace snapshot")[:200],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "root": str(base),
        "files": files,
        "file_count": len(files),
        "bytes": stored_bytes,
    }
    snap_dir = _snapshot_dir(base)
    destination = snap_dir / f"{snapshot_id}.json"
    fd, temp_path = tempfile.mkstemp(dir=snap_dir, prefix=f".{snapshot_id}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, separators=(",", ":"))
        os.replace(temp_path, destination)
    finally:
        Path(temp_path).unlink(missing_ok=True)
    _prune_snapshots(snap_dir)
    return {key: value for key, value in record.items() if key != "files"}


def load_snapshot(root: str | Path, snapshot_id: str) -> dict:
    if not snapshot_id or any(char not in "0123456789abcdef" for char in snapshot_id):
        raise ValueError("Invalid snapshot ID")
    base = _safe_root(root)
    source = _snapshot_dir(base) / f"{snapshot_id}.json"
    if not source.is_file():
        raise FileNotFoundError("Snapshot not found in this workspace")
    record = json.loads(source.read_text(encoding="utf-8"))
    if Path(record.get("root", "")).resolve() != base:
        raise ValueError("Snapshot belongs to a different workspace")
    return record


def compare_snapshot(root: str | Path, snapshot_id: str) -> dict:
    base = _safe_root(root)
    record = load_snapshot(base, snapshot_id)
    current = {}
    for path, raw, sha, size in _walk_workspace(base):
        relative = path.relative_to(base).as_posix()
        current[relative] = {"raw": raw, "sha256": sha, "size": size}
    before = record["files"]
    changes = []
    for name in sorted(set(before) | set(current)):
        old = before.get(name)
        new = current.get(name)
        if old and new is None:
            status = "deleted"
        elif old is None and new is not None:
            status = "added"
        elif old["sha256"] != new["sha256"]:
            status = "modified"
        else:
            continue
        old_omitted = bool(old and (old.get("omitted_content") or old.get("content") is None))
        new_raw = new["raw"] if new is not None else None
        item = {
            "path": name,
            "status": status,
            "before_size": old["size"] if old else 0,
            "after_size": new["size"] if new is not None else 0,
            "restorable": not old_omitted,
        }
        if status in {"modified", "deleted"} and not old_omitted and (status == "deleted" or new_raw is not None):
            try:
                old_text = base64.b64decode(old["content"]).decode("utf-8").splitlines(True)
                new_text = new_raw.decode("utf-8").splitlines(True) if new_raw is not None else []
                if len(old_text) + len(new_text) <= 4000:
                    item["diff"] = "".join(difflib.unified_diff(
                        old_text, new_text, fromfile=f"a/{name}", tofile=f"b/{name}"
                    ))
            except (UnicodeDecodeError, ValueError):
                item["binary"] = True
        elif status == "added" and new_raw is not None:
            try:
                text = new_raw.decode("utf-8").splitlines(True)
                if len(text) <= 2000:
                    item["diff"] = "".join(difflib.unified_diff(
                        [], text, fromfile="/dev/null", tofile=f"b/{name}"
                    ))
            except UnicodeDecodeError:
                item["binary"] = True
        changes.append(item)
    return {
        "snapshot_id": snapshot_id,
        "snapshot_name": record["name"],
        "created_at": record["created_at"],
        "summary": {
            "changed": len(changes),
            "added": sum(x["status"] == "added" for x in changes),
            "modified": sum(x["status"] == "modified" for x in changes),
            "deleted": sum(x["status"] == "deleted" for x in changes),
        },
        "files": changes,
    }


def _safe_workspace_target(base: Path, relative_path: str) -> tuple[Path, str]:
    """Validate relative_path lexically and reject symlinked ancestor directories."""
    raw = Path(relative_path)
    if raw.is_absolute() or not relative_path.strip():
        raise ValueError("File path escapes the workspace")
    lexical = Path(os.path.normpath(base / raw))
    try:
        rel = lexical.relative_to(base)
    except ValueError as exc:
        raise ValueError("File path escapes the workspace") from exc
    if str(rel) in {"", "."} or ".." in rel.parts or rel.parts[0] in EXCLUDED:
        raise ValueError("File path escapes the workspace")
    cursor = base
    for part in rel.parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked ancestor directories are not permitted")
    return base / rel, rel.as_posix()


def restore_snapshot_file(root: str | Path, snapshot_id: str, relative_path: str) -> dict:
    base = _safe_root(root)
    record = load_snapshot(base, snapshot_id)
    candidate, normalized = _safe_workspace_target(base, relative_path)
    saved = record["files"].get(normalized)
    if saved is None:
        if candidate.is_symlink() or candidate.is_file():
            candidate.unlink()
            return {"path": normalized, "action": "deleted"}
        return {"path": normalized, "action": "unchanged"}
    if saved.get("omitted_content") or saved.get("content") is None:
        return {"path": normalized, "action": "skipped_large_file"}
    payload = base64.b64decode(saved["content"], validate=True)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    if candidate.is_symlink():
        candidate.unlink()
    elif candidate.exists() and candidate.is_dir():
        raise ValueError("Cannot restore a file over a directory")
    fd, temp_path = tempfile.mkstemp(dir=candidate.parent, prefix=".omnidev-restore-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        os.replace(temp_path, candidate)
    finally:
        Path(temp_path).unlink(missing_ok=True)
    return {"path": normalized, "action": "restored", "bytes": len(payload)}


def restore_snapshot(root: str | Path, snapshot_id: str) -> dict:
    base = _safe_root(root)
    load_snapshot(base, snapshot_id)
    preview = compare_snapshot(base, snapshot_id)
    restored = []
    for item in preview["files"]:
        restored.append(restore_snapshot_file(base, snapshot_id, item["path"]))
    return {"snapshot_id": snapshot_id, "restored": restored, "count": len(restored)}
