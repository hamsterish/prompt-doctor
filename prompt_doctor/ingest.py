from __future__ import annotations

from datetime import UTC, datetime

import yaml

from prompt_doctor.llm import Judge
from prompt_doctor.models import CATALOG_IDS

_MODEL_IDS = ", ".join(CATALOG_IDS)

COMPILE_SYSTEM = f"""You compile vendor prompting docs into a machine-readable rule pack.

Lead with the outcome. Extract only recommendations that are actually in the source documents.
Do not invent rules. Do not drop house rules: they arrive separately and must not appear in your output.

Each rule needs: id (stable kebab, prefixed by model or 'shared'), title, models ({_MODEL_IDS}; empty means all catalog models), kinds (skill, prompt, memory, lesson), axis (efficiency|bug), severity (high|medium|low), check (what to look for), fix_hint (how to rewrite), source_url, quote (short excerpt from the doc).

Keep check and fix_hint short enough that a human can read them in the UI without scrolling a novel.
Prefer fewer precise rules over a laundry list.
"""

COMPILE_TOOL = {
    "name": "submit_rule_pack",
    "description": "Submit the compiled rule pack.",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["rules"],
        "properties": {
            "rules": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "id",
                        "title",
                        "models",
                        "kinds",
                        "axis",
                        "severity",
                        "check",
                        "fix_hint",
                        "source_url",
                    ],
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "models": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": list(CATALOG_IDS),
                            },
                        },
                        "kinds": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["skill", "prompt", "memory", "lesson"],
                            },
                        },
                        "axis": {"type": "string", "enum": ["efficiency", "bug"]},
                        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                        "check": {"type": "string"},
                        "fix_hint": {"type": "string"},
                        "source_url": {"type": "string"},
                        "quote": {"type": "string"},
                    },
                },
            }
        },
    },
}


def iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def week_id(when: datetime | None = None) -> str:
    when = when or datetime.now(UTC)
    year, week, _ = when.isocalendar()
    return f"{year}-W{week:02d}"


def merge_pack(*, vendor_rules: list[dict], house_rules: list[dict], pack_id: str, sources: list[dict]) -> dict:
    seen: set[str] = set()
    rules: list[dict] = []
    for rule in house_rules + vendor_rules:
        rid = rule["id"]
        if rid in seen:
            continue
        seen.add(rid)
        rules.append(rule)
    return {
        "pack_id": pack_id,
        "fetched_at": iso_now(),
        "sources": sources,
        "rules": rules,
    }


def dump_pack(pack: dict) -> str:
    return yaml.safe_dump(pack, sort_keys=False, allow_unicode=True)


def load_pack(text: str) -> dict:
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or "rules" not in data:
        raise ValueError("rule pack must be a mapping with a rules list")
    return data


def compile_vendor_rules(judge: Judge, *, docs: list[dict], previous: dict | None) -> list[dict]:
    previous_ids = []
    if previous:
        previous_ids = [r.get("id") for r in previous.get("rules", []) if not str(r.get("id", "")).startswith("house/")]
    user = (
        "Compile these source documents into rules.\n"
        f"Previous vendor rule ids (keep stable if the advice is unchanged): {previous_ids}\n\n"
    )
    for doc in docs:
        user += f"## {doc['id']} — {doc['url']}\n\n{doc['text']}\n\n---\n\n"
    payload = judge.complete_tool(system=COMPILE_SYSTEM, user=user, tool=COMPILE_TOOL)
    return list(payload.get("rules") or [])
