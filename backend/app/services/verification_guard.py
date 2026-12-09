"""Keep pre-existing verification inputs and runner configs unchanged during an agent task."""
import hashlib
import os
from pathlib import Path

CONFIG_NAMES = {
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "tox.ini",
    "setup.cfg",
    "setup.py",
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "sitecustomize.py",
    "usercustomize.py",
}

CONFIG_PREFIXES = (
    "jest.config.",
    "vitest.config.",
    "playwright.config.",
    "babel.config.",
)

TEST_DIR_NAMES = {"tests", "test", "__tests__"}
EXCLUDED_WALK_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "target", "build", "dist", ".omnidev"}


def is_protected_config(path: str | Path) -> bool:
    """Return True if path is a test-runner config, Python startup hook, or .git file."""
    candidate = Path(path)
    parts_lower = {part.lower() for part in candidate.parts}
    if ".git" in parts_lower:
        return True
    name_lower = candidate.name.lower()
    if name_lower in CONFIG_NAMES:
        return True
    if name_lower.startswith(CONFIG_PREFIXES) or name_lower.endswith(".pth"):
        return True
    return False


def protected(path: str | Path) -> bool:
    """Return True if path is a verification test input or protected runner config."""
    candidate = Path(path)
    if is_protected_config(candidate):
        return True
    parts_lower = {part.lower() for part in candidate.parts}
    if parts_lower & TEST_DIR_NAMES:
        return True
    name_lower = candidate.name.lower()
    return (
        name_lower.startswith("test_")
        or any(marker in name_lower for marker in (".test.", ".spec."))
        or name_lower.endswith("_test.py")
    )


def _norm_key(relative_path: str | Path) -> str:
    posix = Path(relative_path).as_posix()
    return posix.lower() if os.name == "nt" else posix


def in_baseline(relative_path: str | Path, baseline: dict | None) -> bool:
    """Case-aware lookup of a relative path against a verification baseline."""
    if not baseline:
        return False
    raw = str(relative_path)
    posix = Path(relative_path).as_posix()
    if raw in baseline or posix in baseline:
        return True
    target_norm = _norm_key(relative_path)
    return any(_norm_key(existing) == target_norm for existing in baseline)


def snapshot(root) -> dict[str, str]:
    root = Path(root).resolve()
    result: dict[str, str] = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs:
            candidate = Path(directory) / name
            if candidate.is_symlink() and protected(candidate.relative_to(root)):
                raise RuntimeError("Verification inputs must not be symlinks")
        dirs[:] = [
            d for d in dirs
            if d.lower() not in EXCLUDED_WALK_DIRS and not (Path(directory) / d).is_symlink()
        ]
        for name in files:
            path = Path(directory) / name
            relative = path.relative_to(root)
            if protected(relative):
                if path.is_symlink():
                    raise RuntimeError("Verification inputs must not be symlinks")
                if len(result) >= 5000 or path.stat().st_size > 5_000_000:
                    raise RuntimeError("Verification inputs exceed the snapshot limit")
                result[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def unchanged(root, baseline: dict[str, str]) -> bool:
    try:
        current = snapshot(root)
    except (RuntimeError, OSError):
        return False
    current_by_norm = {_norm_key(path): digest for path, digest in current.items()}
    for path, digest in baseline.items():
        if current_by_norm.get(_norm_key(path)) != digest:
            return False
    # Reject newly injected runner configs / hooks (conftest.py, sitecustomize.py, .pth, etc.)
    baseline_norms = {_norm_key(path) for path in baseline}
    for path in current:
        if _norm_key(path) not in baseline_norms and is_protected_config(path):
            return False
    return True
