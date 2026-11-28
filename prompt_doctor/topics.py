from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from prompt_doctor.bench import DEFAULT_TOPICS
from prompt_doctor.config import Settings, expand, resolved_spots
from prompt_doctor.db import connect
from prompt_doctor.scan import KINDS, scan_spots

STOP = "Report and stop. Do not edit, create, or delete any files."
MIN_FILES = 4
MIN_KINDS = 2
MAX_TOPICS = 6
MIN_TOPICS = 4
MAX_CORPUS = 60
BLURB_LEN = 240

SYSTEM = """You write benchmark questions for a local Claude Code setup.

Each question must need more than one of: a CLAUDE.md (or similar prompt), a skill, and a memory or lesson from the listing. Use names that actually appear. Sound like something they would ask, not a quiz about file quality.

Do not mention Prompt Doctor, scores, findings, or Apply.
Do not tell Claude which file to open.

Return 4 to 6 topics. Title is a few words. Prompt is one question, then exactly:
Report and stop. Do not edit, create, or delete any files.
"""

TOOL = {
    "name": "submit_topics",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["topics"],
        "properties": {
            "topics": {
                "type": "array",
                "minItems": 4,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "title", "prompt"],
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "prompt": {"type": "string"},
                    },
                },
            }
        },
    },
}


def _short(path: str | Path) -> str:
    text = str(path)
    text = re.sub(r"^/Users/[^/]+", "~", text)
    return re.sub(r"^/home/[^/]+", "~", text)


def file_blurb(path: str | Path, limit: int = BLURB_LEN) -> str:
    try:
        text = Path(path).expanduser().read_text(errors="replace")[:4000]
    except OSError:
        return ""
    return re.sub(r"\s+", " ", text).strip()[:limit]


def catalog_items(db_path: Path) -> list[dict[str, str]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, kind, path, name FROM artifacts ORDER BY kind, name"
        ).fetchall()
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "path": row["path"],
                "name": row["name"],
                "blurb": file_blurb(row["path"]),
            }
        )
    return items


def walk_items(settings: Settings, *, project_cwd: str | None = None) -> list[dict[str, str]]:
    cfg = settings.scan
    cwd = expand(project_cwd or settings.bench.cwd)
    spots = [(expand(s.path), frozenset(s.kinds)) for s in resolved_spots(cfg) if s.kinds]
    if not any(path == cwd for path, _kinds in spots):
        spots.append((cwd, frozenset(KINDS)))
    found = scan_spots(spots, exclude_globs=cfg.excludes)
    return [
        {
            "id": art.id,
            "kind": art.kind,
            "path": str(art.path),
            "name": art.name,
            "blurb": file_blurb(art.path),
        }
        for art in found
    ]


def collect_corpus(settings: Settings, *, project_cwd: str | None = None) -> dict[str, Any]:
    db_path = settings.db_path()
    items = catalog_items(db_path) if db_path.exists() else []
    source = "catalog"
    if not items:
        items = walk_items(settings, project_cwd=project_cwd)
        source = "walk"
    kinds: dict[str, int] = {}
    for item in items:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    return {"source": source, "items": items, "kinds": kinds, "count": len(items)}


def pick_items(items: list[dict[str, str]], limit: int = MAX_CORPUS) -> list[dict[str, str]]:
    quotas = {"prompt": 15, "skill": 25, "memory": 15, "lesson": 10}
    chosen: list[dict[str, str]] = []
    for kind, cap in quotas.items():
        bucket = [item for item in items if item.get("kind") == kind]
        chosen.extend(bucket[:cap])
        if len(chosen) >= limit:
            break
    return chosen[:limit]


def corpus_is_thin(corpus: dict[str, Any]) -> bool:
    return corpus["count"] < MIN_FILES or len(corpus.get("kinds") or {}) < MIN_KINDS


def format_corpus(items: list[dict[str, str]]) -> str:
    lines = [
        "Local files this machine would load. Write questions that cross a prompt, a skill, and a memory.",
        "",
    ]
    for item in items:
        lines.append(f"{item['kind']}\t{item['name']}\t{_short(item['path'])}")
        if item.get("blurb"):
            lines.append(f"  {item['blurb']}")
    return "\n".join(lines)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "topic"


def ensure_stop(prompt: str) -> str:
    text = prompt.strip()
    if "do not edit" in text.lower():
        return text
    if text.endswith("."):
        return f"{text} {STOP}"
    return f"{text}. {STOP}"


def normalize_topics(raw: list[dict] | None) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw or []:
        title = str(item.get("title") or "").strip()
        prompt = ensure_stop(str(item.get("prompt") or ""))
        if not prompt:
            continue
        topic_id = _slug(str(item.get("id") or title or "topic"))
        base = topic_id
        n = 2
        while topic_id in seen:
            topic_id = f"{base}-{n}"
            n += 1
        seen.add(topic_id)
        cleaned.append({"id": topic_id, "title": title or topic_id, "prompt": prompt})
        if len(cleaned) >= MAX_TOPICS:
            break
    return cleaned


def propose_topics(
    corpus: dict[str, Any],
    *,
    invoke: Callable[..., dict],
) -> list[dict[str, str]]:
    picked = pick_items(corpus["items"])
    payload = invoke(
        system=SYSTEM,
        user=format_corpus(picked),
        tool=TOOL,
    )
    topics = normalize_topics(payload.get("topics") if isinstance(payload, dict) else None)
    if len(topics) < 2:
        raise ValueError("generate returned no usable topics")
    return topics


def generate_topics(
    settings: Settings,
    *,
    invoke: Callable[..., dict] | None = None,
    on_progress: Callable[[dict], None] | None = None,
    project_cwd: str | None = None,
) -> dict[str, Any]:
    def emit(detail: dict) -> None:
        if on_progress:
            on_progress(detail)

    emit({"phase": "collect", "current": "Reading local files"})
    corpus = collect_corpus(settings, project_cwd=project_cwd)
    emit(
        {
            "phase": "collect",
            "current": f"Found {corpus['count']} files",
            "count": corpus["count"],
            "source": corpus["source"],
            "kinds": corpus["kinds"],
        }
    )
    if corpus_is_thin(corpus):
        return {
            "phase": "done",
            "used_defaults": True,
            "source": "defaults",
            "topics": list(DEFAULT_TOPICS),
            "count": corpus["count"],
            "kinds": corpus["kinds"],
            "reason": "not enough local CLAUDE.md / skills / memory to generate from",
        }
    emit({"phase": "ask", "current": "Asking Claude for topics", "count": corpus["count"]})
    runner = invoke
    if runner is None:
        raise ValueError("invoke is required")
    topics = propose_topics(corpus, invoke=runner)
    return {
        "phase": "done",
        "used_defaults": False,
        "source": corpus["source"],
        "topics": topics,
        "count": corpus["count"],
        "kinds": corpus["kinds"],
    }
