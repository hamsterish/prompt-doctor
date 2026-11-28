from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from prompt_doctor.db import connect
from prompt_doctor.llm import Judge
from prompt_doctor.models import CATALOG_IDS
from prompt_doctor.scan import content_hash

AUDIT_CHAR_LIMIT = 40_000


def iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit_system(model_ids: list[str], *, rules: list[dict] | None = None) -> str:
    names = ", ".join(model_ids)
    text = f"""Audit one local artifact against the rule pack. Be terse.
Score only: {names}. Each gets efficiency and bug 0-100 (higher better).
efficiency = less token waste. bug = fewer contradictions / known-failure instructions.
old_text must be an exact quote. Smallest fix. Skip anything you cannot quote.
Flag repeated instructions in this file and overlap with the sibling catalog.
Do not restate deterministic_dups already listed. No whole-file rewrites.
Dated snapshots belong in memory, not skills. why: one or two sentences.
Do not invent scores for models not in the list.
"""
    if rules is not None:
        text += f"\n<rules>\n{json.dumps(rules, separators=(',', ':'))}\n</rules>\n"
    return text


VERIFY_SYSTEM = """You are the orchestrator checking a cheaper worker's audit.
Keep a finding only if old_text is an exact quote and the issue is real.
Drop duplicates, invented issues, and whole-file rewrites.
Adjust scores if the worker was off. Do not add findings you cannot quote.
Do not add scores for models the worker was not asked to score.
Return the final scores and findings only.
"""


def audit_tool(model_ids: list[str]) -> dict:
    ids = list(model_ids) or list(CATALOG_IDS)
    pair = {
        "type": "object",
        "additionalProperties": False,
        "required": ["efficiency", "bug"],
        "properties": {
            "efficiency": {"type": "integer", "minimum": 0, "maximum": 100},
            "bug": {"type": "integer", "minimum": 0, "maximum": 100},
        },
    }
    return {
        "name": "submit_audit",
        "description": "Submit scores and findings for this artifact.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["scores", "findings"],
            "properties": {
                "scores": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ids,
                    "properties": {model: pair for model in ids},
                },
                "findings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": [
                            "rule_id",
                            "models",
                            "axis",
                            "severity",
                            "title",
                            "why",
                            "old_text",
                            "new_text",
                        ],
                        "properties": {
                            "rule_id": {"type": "string"},
                            "models": {
                                "type": "array",
                                "items": {"type": "string", "enum": ids},
                            },
                            "axis": {"type": "string", "enum": ["efficiency", "bug"]},
                            "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                            "title": {"type": "string"},
                            "why": {"type": "string"},
                            "source_url": {"type": "string"},
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string"},
                        },
                    },
                },
            },
        },
    }


def truncate(text: str) -> tuple[str, bool]:
    if len(text) <= AUDIT_CHAR_LIMIT:
        return text, False
    head = text[:28_000]
    tail = text[-8_000:]
    return head + "\n\n[... truncated for audit ...]\n\n" + tail, True


def slim_rules(rules: list[dict]) -> list[dict]:
    keys = ("id", "title", "kinds", "axis", "severity", "check", "fix_hint")
    return [{k: r[k] for k in keys if r.get(k) is not None} for r in rules]


def relevant_rules(pack: dict, kind: str, *, model_ids: list[str] | None = None) -> list[dict]:
    enabled = set(model_ids or CATALOG_IDS)
    out = []
    for rule in pack.get("rules") or []:
        kinds = rule.get("kinds") or ["skill", "prompt", "memory", "lesson"]
        if kind not in kinds:
            continue
        rule_models = rule.get("models") or []
        if rule_models and not enabled.intersection(rule_models):
            continue
        out.append(rule)
    return out


def prune_payload(payload: dict, model_ids: list[str]) -> dict:
    enabled = set(model_ids)
    scores = {
        key: value
        for key, value in (payload.get("scores") or {}).items()
        if key in enabled
    }
    findings = []
    for raw in payload.get("findings") or []:
        tagged = list(raw.get("models") or [])
        if tagged:
            models = [m for m in tagged if m in enabled]
            if not models:
                continue
        else:
            models = list(model_ids)
        item = dict(raw)
        item["models"] = models
        findings.append(item)
    return {**payload, "scores": scores, "findings": findings}


def merge_findings(*groups: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out: list[dict] = []
    for group in groups:
        for raw in group or []:
            key = (raw.get("rule_id"), raw.get("old_text"))
            if key in seen:
                continue
            seen.add(key)
            out.append(raw)
    return out


def needs_verify(payload: dict, det: list[dict], *, mode: str) -> bool:
    if mode == "never":
        return False
    if mode == "always":
        return True
    findings = list(payload.get("findings") or []) + list(det or [])
    if any(f.get("severity") == "high" for f in findings):
        return True
    if len(payload.get("findings") or []) >= 6:
        return True
    for pair in (payload.get("scores") or {}).values():
        if not isinstance(pair, dict):
            continue
        if min(pair.get("efficiency", 100), pair.get("bug", 100)) < 60:
            return True
    return bool(det)


def _quote_excerpts(text: str, findings: list[dict], *, radius: int = 400) -> str:
    chunks = []
    for raw in findings:
        quote = raw.get("old_text") or ""
        if not quote:
            continue
        pos = text.find(quote)
        if pos < 0:
            continue
        lo = max(0, pos - radius)
        hi = min(len(text), pos + len(quote) + radius)
        chunks.append(text[lo:hi])
    if not chunks:
        return text[:8_000]
    # keep excerpts small
    joined = "\n\n---\n\n".join(chunks[:12])
    return joined[:16_000]


def audit_artifact(
    judge: Judge,
    *,
    artifact: dict,
    text: str,
    pack: dict,
    catalog: str = "",
    deterministic: list[dict] | None = None,
    model_ids: list[str] | None = None,
) -> dict:
    ids = list(model_ids or CATALOG_IDS)
    body, truncated = truncate(text)
    rules = slim_rules(relevant_rules(pack, artifact["kind"], model_ids=ids))
    parts = [
        f"kind: {artifact['kind']}",
        f"name: {artifact['name']}",
        f"path: {artifact['path']}",
        f"truncated: {truncated}",
        f"<artifact>\n{body}\n</artifact>",
    ]
    if catalog:
        parts.append(f"<siblings>\n{catalog}\n</siblings>")
    if deterministic:
        parts.append(
            f"<deterministic_dups>\n{json.dumps(deterministic, separators=(',', ':'))}\n</deterministic_dups>"
        )
    payload = judge.complete_tool(
        system=audit_system(ids, rules=rules),
        user="\n".join(parts),
        tool=audit_tool(ids),
    )
    return prune_payload(payload, ids)


def verify_audit(
    orchestrator: Judge,
    *,
    artifact: dict,
    text: str,
    worker_payload: dict,
    model_ids: list[str] | None = None,
) -> dict:
    ids = list(model_ids or CATALOG_IDS)
    findings = worker_payload.get("findings") or []
    excerpt = text if len(text) <= 8_000 else _quote_excerpts(text, findings)
    user = (
        f"kind: {artifact['kind']}\n"
        f"name: {artifact['name']}\n"
        f"<worker_scores>{json.dumps(worker_payload.get('scores') or {}, separators=(',', ':'))}</worker_scores>\n"
        f"<worker_findings>{json.dumps(findings, separators=(',', ':'))}</worker_findings>\n"
        f"<excerpt>\n{excerpt}\n</excerpt>\n"
    )
    payload = orchestrator.complete_tool(
        system=VERIFY_SYSTEM, user=user, tool=audit_tool(ids)
    )
    return prune_payload(payload, ids)


def persist_audit(
    db_path: Path,
    *,
    artifact: dict,
    pack_id: str,
    judge_model: str,
    payload: dict,
    file_text: str,
) -> dict:
    now = iso_now()
    audit_id = str(uuid.uuid4())
    findings = []
    for raw in payload.get("findings") or []:
        old = raw.get("old_text") or ""
        if old and old not in file_text:
            continue
        findings.append(raw)
    scores = payload.get("scores") or {}
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audits (id, artifact_id, pack_id, created_at, scores_json, judge_model)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (audit_id, artifact["id"], pack_id, now, json.dumps(scores), judge_model),
        )
        conn.execute(
            "UPDATE artifacts SET last_audited_at = ?, last_pack_id = ?, content_hash = ? WHERE id = ?",
            (now, pack_id, content_hash(file_text), artifact["id"]),
        )
        # prior pending findings on this artifact are superseded
        conn.execute(
            "UPDATE findings SET status = 'superseded' WHERE artifact_id = ? AND status IN ('pending', 'snoozed')",
            (artifact["id"],),
        )
        for raw in findings:
            conn.execute(
                """
                INSERT INTO findings (
                    id, audit_id, artifact_id, rule_id, models_json, axis, severity,
                    title, why, source_url, old_text, new_text, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    str(uuid.uuid4()),
                    audit_id,
                    artifact["id"],
                    raw["rule_id"],
                    json.dumps(raw.get("models") or []),
                    raw["axis"],
                    raw["severity"],
                    raw["title"],
                    raw["why"],
                    raw.get("source_url"),
                    raw.get("old_text") or "",
                    raw.get("new_text") or "",
                ),
            )
    return {"audit_id": audit_id, "finding_count": len(findings), "scores": scores}
