"""Deterministic overlap checks — cheaper than asking the model to notice."""

from __future__ import annotations

import re
from pathlib import Path

from prompt_doctor.models import CATALOG_IDS
from prompt_doctor.scan import content_hash

_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub(" ", text.strip().lower())


def unique_window(text: str, snippet: str, *, prefer_second: bool = False) -> str | None:
    """Return a substring containing snippet that appears once in text."""
    if not snippet or snippet not in text:
        return None
    if text.count(snippet) == 1:
        return snippet
    start_at = 0
    if prefer_second:
        first = text.find(snippet)
        start_at = first + 1 if first >= 0 else 0
    pos = text.find(snippet, start_at)
    if pos < 0:
        pos = text.find(snippet)
    if pos < 0:
        return None
    for pad in (24, 48, 96, 160, 240):
        lo = max(0, pos - pad)
        hi = min(len(text), pos + len(snippet) + pad)
        window = text[lo:hi]
        if window and text.count(window) == 1:
            return window
    return None


def repeated_blocks(text: str, *, min_len: int = 80) -> list[str]:
    """Paragraphs that appear more than once (normalized)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) >= min_len]
    seen: dict[str, str] = {}
    dups: list[str] = []
    found: set[str] = set()
    for para in paras:
        key = _norm(para)
        if key in seen and key not in found:
            dups.append(para)
            found.add(key)
        else:
            seen.setdefault(key, para)
    return dups


def sibling_catalog(rows: list[dict], *, artifact: dict, limit: int = 40) -> str:
    """Compact index of other artifacts so the worker can spot overlap without a second pass."""
    kind = artifact.get("kind")
    own_id = artifact.get("id")
    related = []
    for row in rows:
        if row.get("id") == own_id:
            continue
        other_kind = row.get("kind")
        if kind in {"memory", "lesson"} and other_kind not in {"skill", "memory", "lesson"}:
            continue
        if kind == "skill" and other_kind not in {"skill", "memory", "lesson"}:
            continue
        if kind == "prompt" and other_kind != "prompt":
            continue
        related.append(row)
    related.sort(key=lambda r: (0 if r.get("kind") == kind else 1, r.get("name") or ""))
    lines = []
    for row in related[:limit]:
        blurb = (row.get("blurb") or "").replace("\t", " ").replace("\n", " ")
        lines.append(f"{row.get('kind')}\t{row.get('name')}\t{row.get('path')}\t{blurb}")
    return "\n".join(lines)


def catalog_row(item: dict) -> dict:
    path = Path(item["path"])
    blurb = ""
    digest = item.get("content_hash") or ""
    try:
        # Prefer a short read for the one-line blurb; only hash if we don't already have it.
        if digest:
            raw = path.read_text(errors="replace")[:2000]
        else:
            raw = path.read_text(errors="replace")
            digest = content_hash(raw)
            raw = raw[:2000]
        for line in raw.splitlines():
            if line.strip():
                blurb = line.strip()[:80]
                break
    except OSError:
        pass
    return {
        "id": item["id"],
        "kind": item.get("kind"),
        "name": item.get("name"),
        "path": item.get("path"),
        "blurb": blurb,
        "content_hash": digest,
    }


def deterministic_findings(
    artifact: dict,
    text: str,
    catalog: list[dict],
    *,
    model_ids: list[str] | None = None,
) -> list[dict]:
    """Exact-hash twins and repeated paragraphs. Quotes must be unique so Apply still works."""
    models = list(model_ids or CATALOG_IDS)
    findings: list[dict] = []
    own_hash = content_hash(text)
    for other in catalog:
        if other.get("id") == artifact.get("id"):
            continue
        if other.get("content_hash") != own_hash:
            continue
        quote = unique_window(text, text[:160].split("\n")[0] if text.strip() else "")
        if not quote:
            continue
        findings.append(
            {
                "rule_id": "house/duplicate-artifact",
                "models": list(models),
                "axis": "efficiency",
                "severity": "high",
                "title": f"Duplicate of {other.get('name')}",
                "why": (
                    f"This file is byte-identical to {other.get('path')}. "
                    "Keeping both wastes context every time a model loads them."
                ),
                "source_url": "house",
                "old_text": quote,
                "new_text": quote,
            }
        )
        break
    for block in repeated_blocks(text):
        window = unique_window(text, block, prefer_second=True)
        if not window or window.count(block) != 1:
            # deleting the later copy: replace window with window-minus-block
            continue
        trimmed = window.replace(block, "", 1).strip("\n")
        findings.append(
            {
                "rule_id": "house/repeated-instructions",
                "models": list(models),
                "axis": "efficiency",
                "severity": "medium",
                "title": "Same instruction written twice",
                "why": "The model pays for both copies. Keep one.",
                "source_url": "house",
                "old_text": window,
                "new_text": trimmed,
            }
        )
    return findings
