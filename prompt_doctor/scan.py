from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from prompt_doctor.graph import extract_graph_prompts

KIND_SKILL = "skill"
KIND_PROMPT = "prompt"
KIND_MEMORY = "memory"
KIND_LESSON = "lesson"
KIND_GRAPH = "graph"
# KIND_GRAPH is deliberately not part of KINDS: it isn't a default scan-spot
# kind (a graph is JSON, discovered by CI's changed-file classification, not
# by a directory walk over ~/.claude / ~/.cursor).
KINDS = (KIND_SKILL, KIND_PROMPT, KIND_MEMORY, KIND_LESSON)
# Every kind classify() can return, for callers (pd ci) that must not drop a
# kind just because it isn't part of the default full-tree scan set above.
PROMPT_BEARING_KINDS = (KIND_SKILL, KIND_PROMPT, KIND_MEMORY, KIND_LESSON, KIND_GRAPH)

PROMPT_NAMES = {"CLAUDE.md", "AGENTS.md", ".cursorrules"}
PROMPT_SUFFIXES = {".mdc"}

SKIP_DIR_NAMES = {
    "node_modules",
    ".git",
    "dist",
    ".venv",
    "__pycache__",
    "deps",
    ".token-optimizer",
    ".idea",
    ".pytest_cache",
}


@dataclass(frozen=True)
class Artifact:
    kind: str
    path: Path
    name: str

    @property
    def id(self) -> str:
        digest = hashlib.sha256(str(self.path).encode()).hexdigest()[:16]
        return f"{self.kind}-{digest}"


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# Agent-graph JSON files are small, hand-authored pipeline definitions — the
# fixture in tests/test_graph.py is well under 1 KB. 1 MB comfortably exceeds
# any realistic graph while still short-circuiting large generated JSON
# (package-lock.json, tsconfig.json, data dumps) before a full parse — those
# are the kind of files a broad `**/*.json` scan pattern would pull in
# alongside real graphs.
_GRAPH_SIZE_CAP_BYTES = 1_000_000
# Every file classify() calls KIND_GRAPH has at least one node with an
# `instanceConfiguration` whose prompt/systemPrompt is a plain string — that
# is the only thing extract_graph_prompts() looks for. A cheap substring
# check on the raw text lets us skip json.loads entirely for ordinary JSON
# that lacks the key, at the cost of a plain string read.
_GRAPH_MARKER = '"instanceConfiguration"'


def _looks_like_prompt_graph(path: Path) -> bool:
    try:
        if path.stat().st_size > _GRAPH_SIZE_CAP_BYTES:
            return False
        raw = path.read_text(errors="replace")
    except OSError:
        return False
    if _GRAPH_MARKER not in raw:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    return bool(extract_graph_prompts(data))


def classify(path: Path) -> str | None:
    if not path.is_file():
        return None
    name = path.name
    parts = set(path.parts)
    suffix = path.suffix.lower()
    if suffix == ".json":
        return KIND_GRAPH if _looks_like_prompt_graph(path) else None
    if suffix not in {".md", ".mdc", ".txt"} and name not in PROMPT_NAMES:
        return None
    if name == "SKILL.md":
        return KIND_SKILL
    if name == "MEMORY.md":
        return KIND_MEMORY
    if "lessons" in parts or re.search(r"lesson", name, re.IGNORECASE):
        return KIND_LESSON
    if "memory" in parts and suffix == ".md":
        return KIND_MEMORY
    if name in PROMPT_NAMES:
        return KIND_PROMPT
    if suffix in PROMPT_SUFFIXES:
        return KIND_PROMPT
    if ".cursor" in parts and "rules" in parts:
        return KIND_PROMPT
    parent = path.parent.name
    if parent in {"references", "docs", "playbooks", "resources"} and "skills" in str(path):
        return KIND_SKILL
    return None


def display_name(path: Path, kind: str) -> str:
    if kind == KIND_SKILL and path.name == "SKILL.md":
        return path.parent.name
    if kind == KIND_SKILL:
        skill_root = path.parent
        while skill_root.name in {"references", "docs", "playbooks", "resources"}:
            skill_root = skill_root.parent
        return f"{skill_root.name} / {path.name}"
    if kind == KIND_MEMORY:
        return f"memory · {path.parent.parent.name}"
    return path.name


def _excluded(path: Path, exclude_globs: list[str]) -> bool:
    posix = path.as_posix()
    for part in path.parts:
        if part in SKIP_DIR_NAMES:
            return True
        if part == "prompt-doctor":
            return True
    return any(path.match(glob) or Path(posix).match(glob) for glob in exclude_globs)


def _iter_files(root: Path):
    if root.is_file():
        yield root
        return
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in root.walk(on_error=lambda _err: None):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        for filename in filenames:
            yield dirpath / filename


def scan_spots(
    spots: list[tuple[Path, frozenset[str] | set[str]]],
    *,
    exclude_globs: list[str],
) -> list[Artifact]:
    found: dict[Path, Artifact] = {}
    for root, kinds in spots:
        if not kinds or not root.exists():
            continue
        allowed = frozenset(kinds)
        for file_path in _iter_files(root):
            if _excluded(file_path, exclude_globs):
                continue
            kind = classify(file_path)
            if not kind or kind not in allowed:
                continue
            resolved = file_path.resolve()
            found[resolved] = Artifact(kind=kind, path=resolved, name=display_name(resolved, kind))
    return sorted(found.values(), key=lambda a: (a.kind, a.name.lower(), str(a.path)))


def scan_roots(
    roots: list[Path],
    *,
    exclude_globs: list[str],
    kinds: frozenset[str] | set[str] | None = None,
) -> list[Artifact]:
    allowed = frozenset(kinds) if kinds is not None else frozenset(KINDS)
    return scan_spots([(root, allowed) for root in roots], exclude_globs=exclude_globs)


def _paths_overlap(left: Path, right: Path) -> bool:
    try:
        a = left.expanduser().resolve()
        b = right.expanduser().resolve()
    except OSError:
        return False
    try:
        a.relative_to(b)
        return True
    except ValueError:
        pass
    try:
        b.relative_to(a)
        return True
    except ValueError:
        return False


def in_scope(path: str | Path, scopes: Path | list[Path]) -> bool:
    """True if path is under any scope, or is a file in a parent directory of one."""
    roots = [scopes] if isinstance(scopes, Path) else list(scopes)
    if not roots:
        return True
    art = Path(path).expanduser().resolve()
    for root in roots:
        base = root.expanduser().resolve()
        try:
            art.relative_to(base)
            return True
        except ValueError:
            pass
        try:
            base.relative_to(art.parent)
            return True
        except ValueError:
            continue
    return False


def place_label(path: str | Path) -> str:
    parent = Path(path).expanduser().parent
    parts = [p for p in parent.parts if p not in {"/", ""}]
    tail = parts[-2:] if len(parts) >= 2 else parts
    return "/".join(tail) or str(parent)


def ancestor_prompt_roots(scope: Path) -> list[Path]:
    found: list[Path] = []
    here = scope if scope.is_dir() else scope.parent
    for parent in here.parents:
        for name in PROMPT_NAMES:
            candidate = parent / name
            if candidate.is_file():
                found.append(candidate)
        rules = parent / ".cursor" / "rules"
        if rules.is_dir():
            found.append(rules)
    return found


def scoped_scan_roots(configured: list[Path], scopes: Path | list[Path]) -> list[Path]:
    """Selected directories (and what's under them) plus prompt files walking up."""
    roots = [scopes] if isinstance(scopes, Path) else list(scopes)
    out: list[Path] = []
    for scope in roots:
        root = scope.expanduser().resolve()
        out.append(root)
        for item in configured:
            try:
                resolved = item.expanduser().resolve()
            except OSError:
                continue
            if not resolved.exists():
                continue
            try:
                resolved.relative_to(root)
            except ValueError:
                continue
            out.append(resolved)
        out.extend(ancestor_prompt_roots(root))
    seen: set[Path] = set()
    unique: list[Path] = []
    for item in out:
        key = item.resolve() if item.exists() else item
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def scoped_scan_spots(
    spots: list[tuple[Path, frozenset[str] | set[str]]],
    scopes: Path | list[Path],
) -> list[tuple[Path, frozenset[str]]]:
    """Walk each scope with kinds inherited from overlapping spots."""
    roots = [scopes] if isinstance(scopes, Path) else list(scopes)
    out: list[tuple[Path, frozenset[str]]] = []
    for scope in roots:
        root = scope.expanduser().resolve()
        inherited: set[str] = set()
        for path, kinds in spots:
            if _paths_overlap(path, root):
                inherited.update(kinds)
        allowed = frozenset(inherited) if inherited else frozenset(KINDS)
        out.append((root, allowed))
        if KIND_PROMPT in allowed:
            for prompt_root in ancestor_prompt_roots(root):
                out.append((prompt_root, frozenset({KIND_PROMPT})))
    merged: dict[Path, set[str]] = {}
    order: list[Path] = []
    for path, kinds in out:
        key = path.resolve() if path.exists() else path
        if key not in merged:
            order.append(key)
            merged[key] = set()
        merged[key].update(kinds)
    return [(path, frozenset(merged[path])) for path in order]
