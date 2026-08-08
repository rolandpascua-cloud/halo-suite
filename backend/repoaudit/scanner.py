"""Local-repository scanning for the Repo Auditor feature.

Everything here operates on a user-supplied filesystem path, unlike every
other collector in this app (which reads fixed host locations) -- so path
validation is not optional politeness, it's the thing standing between "scan
my project" and an arbitrary-read primitive. `resolve_repo_path` is the only
sanctioned way to turn a user string into a `Path` used anywhere below.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EXCLUDE_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "vendor",
    "coverage",
    ".idea",
    ".vscode",
    "egg-info",
}

MAX_TREE_ENTRIES = 4000
MAX_HOTSPOT_FILES = 3000
CODE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".rb", ".php",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".swift", ".scala", ".vue", ".svelte",
}

MANIFESTS = (
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "go.mod",
    "Cargo.toml",
    "Gemfile",
    "composer.json",
    "pom.xml",
    "build.gradle",
)


class RepoPathError(ValueError):
    pass


def resolve_repo_path(raw_path: str) -> Path:
    """Expand, resolve, and sanity-check a user-supplied repo path.

    Deliberately permissive about *where* on the filesystem this points --
    unlike reports_dir's containment check, the whole point here is letting
    the user pick any repo they own -- but it must exist, be a real
    directory (not a symlink to a device or similar), and not be an empty
    string that would resolve to a surprising cwd-relative location.
    """
    if not raw_path or not raw_path.strip():
        raise RepoPathError("no path given")
    path = Path(raw_path).expanduser().resolve()
    if not path.exists():
        raise RepoPathError(f"path does not exist: {path}")
    if not path.is_dir():
        raise RepoPathError(f"not a directory: {path}")
    return path


def _iter_files(root: Path):
    for entry in root.rglob("*"):
        if entry.is_dir():
            continue
        if any(part in EXCLUDE_DIRS or part.endswith(".egg-info") for part in entry.relative_to(root).parts):
            continue
        yield entry


def file_tree(root: Path, *, max_entries: int = MAX_TREE_ENTRIES) -> dict[str, Any]:
    """A flat list of relative paths (files and directories), depth-sorted --
    simpler to hand to a model than a nested structure, and just as
    reconstructible into a tree by the model itself (which is exactly what
    the audit prompt asks it to render first)."""
    entries: list[str] = []
    truncated = False
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        entries.append(str(rel) + ("/" if entry.is_dir() else ""))
        if len(entries) >= max_entries:
            truncated = True
            break
    return {"root": str(root), "entries": entries, "truncated": truncated, "total_shown": len(entries)}


def _parse_package_json(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"parse_error": str(exc)}
    return {
        "name": data.get("name"),
        "version": data.get("version"),
        "dependencies": data.get("dependencies", {}),
        "devDependencies": data.get("devDependencies", {}),
        "scripts": list(data.get("scripts", {}).keys()),
    }


def dependency_manifests(root: Path) -> dict[str, Any]:
    """Finds and parses recognised manifest files anywhere up to 2 levels
    deep (monorepos commonly keep the manifest in a subpackage, not root) --
    parsing what structure we can (package.json fully; everything else as
    raw text, since requirements.txt/go.mod/Cargo.toml are cheap for the
    model to read directly and not worth a bespoke parser each)."""
    found: list[dict[str, Any]] = []
    for name in MANIFESTS:
        for match in sorted(root.rglob(name)):
            rel = match.relative_to(root)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if len(rel.parts) > 3:
                continue
            try:
                text = match.read_text(errors="ignore")
            except OSError as exc:
                found.append({"path": str(rel), "error": str(exc)})
                continue
            entry: dict[str, Any] = {"path": str(rel), "manifest": name}
            if name == "package.json":
                entry["parsed"] = _parse_package_json(text)
            else:
                entry["raw"] = text[:4000]
            found.append(entry)
    return {"manifests": found}


def hotspots(root: Path, *, top_n: int = 10, max_files: int = MAX_HOTSPOT_FILES) -> dict[str, Any]:
    """Ranks source files by line count as a cheap, dependency-free proxy for
    complexity/maintenance risk -- no AST parsing across arbitrary
    languages, just a signal good enough to point the model at candidates it
    should actually read via other means (it only gets sizes here, not
    content)."""
    scored: list[tuple[int, str]] = []
    scanned = 0
    for entry in root.rglob("*"):
        if entry.is_dir() or entry.suffix not in CODE_SUFFIXES:
            continue
        rel = entry.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        scanned += 1
        if scanned > max_files:
            break
        try:
            lines = sum(1 for _ in entry.open(errors="ignore"))
        except OSError:
            continue
        scored.append((lines, str(rel)))
    scored.sort(reverse=True)
    top = [{"path": p, "lines": n} for n, p in scored[:top_n]]
    return {"top_files_by_line_count": top, "files_scanned": scanned}


def entry_points(root: Path) -> dict[str, Any]:
    """Common entry-point filename conventions across ecosystems -- a
    heuristic list, not a build-graph analysis, deliberately kept simple
    since the model is expected to reason about these, not this code."""
    candidates = (
        "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py",
        "index.js", "index.ts", "main.js", "main.ts", "server.js", "server.ts",
        "main.go", "main.rs", "Main.java", "Program.cs",
    )
    found = []
    for entry in root.rglob("*"):
        if entry.is_dir() or entry.name not in candidates:
            continue
        rel = entry.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if len(rel.parts) > 4:
            continue
        found.append(str(rel))
    return {"likely_entry_points": sorted(found)}
