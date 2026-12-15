"""Audit-agnostic before/after measurement for one model.

Separate from the apply-tied Benchmark tab. Same protocol (Claude Code in a
project folder, warmup discarded, median of measured runs, writes blocked).
Each run has a UTC date-time id and a note. Comparison is an explicit pair,
not "latest baseline vs latest after" across every experiment.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prompt_doctor.bench import (
    ARMS,
    compare_summaries,
    invoke_claude,
    summarize_samples,
)
from prompt_doctor.db import connect
from prompt_doctor.llm import JudgeError, JudgeStopped
from prompt_doctor.models import CATALOG, LABELS, resolve_target_model

# Catalog id -> value passed to `claude --model`. Full ids, not `opus` / `sonnet`:
# those move to each new release, so a run would stop measuring the model it is
# labelled with. Unknown ids pass through so a gateway-specific name still works.
CLI_ALIASES = {
    "fable-5.2": "claude-fable-5-2",
    "opus-5.5": "claude-opus-5-5",
    "sonnet-5.5": "claude-sonnet-5-5",
    "haiku-5.5": "claude-haiku-5-5",
    "fable-5": "claude-fable-5",
    "opus-5": "claude-opus-5",
    "sonnet-5": "claude-sonnet-5",
    "haiku-4.5": "claude-haiku-4-5",
    "grok-4.6": "grok-4.6",
}


def resolve_agent_model(model: str) -> str:
    text = (model or "").strip()
    if not text:
        raise ValueError("model is required")
    return CLI_ALIASES.get(text, text)


def model_key(model: str) -> str:
    text = (model or "").strip()
    if not text:
        return ""
    try:
        return resolve_target_model(text)
    except ValueError:
        return text.lower()


def mint_run_id(now: datetime | None = None, *, existing: set[str] | None = None) -> str:
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
    taken = existing or set()
    if stamp not in taken:
        return stamp
    n = 2
    while f"{stamp}-{n}" in taken:
        n += 1
    return f"{stamp}-{n}"


def require_note(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError("add a note for this run")
    return text


def load_samples(db_path: Path, run_id: str) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM compare_samples WHERE run_id = ? ORDER BY topic_id, attempt",
            (run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def load_run(db_path: Path, run_id: str) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM compare_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    if data.get("summary_json"):
        data["summary"] = json.loads(data["summary_json"])
    if data.get("topics_json"):
        data["topics"] = json.loads(data["topics_json"])
    data["samples"] = load_samples(db_path, run_id)
    return data


def list_runs(db_path: Path, *, limit: int = 50) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, created_at, finished_at, arm, baseline_id, description,
                   cwd, model, effort, repeats, status
            FROM compare_runs
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def latest_open_run(db_path: Path, arm: str | None = None) -> dict | None:
    with connect(db_path) as conn:
        if arm:
            row = conn.execute(
                """
                SELECT id FROM compare_runs
                WHERE arm = ? AND status IN ('running', 'paused')
                ORDER BY created_at DESC LIMIT 1
                """,
                (arm,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT id FROM compare_runs
                WHERE status IN ('running', 'paused')
                ORDER BY created_at DESC LIMIT 1
                """
            ).fetchone()
    if not row:
        return None
    return load_run(db_path, row["id"])


def _ok_runs(db_path: Path) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM compare_runs
            WHERE status = 'ok'
            ORDER BY created_at DESC
            """
        ).fetchall()
    out = []
    for row in rows:
        data = dict(row)
        if data.get("summary_json"):
            data["summary"] = json.loads(data["summary_json"])
        out.append(data)
    return out


def latest_baseline_for(db_path: Path, *, model: str, cwd: str) -> dict | None:
    want_model = model_key(model)
    want_cwd = str(Path(cwd).expanduser().resolve()) if cwd else cwd
    for run in _ok_runs(db_path):
        if run.get("arm") != "baseline":
            continue
        if model_key(run.get("model") or "") != want_model:
            continue
        if str(run.get("cwd") or "") != want_cwd:
            continue
        return load_run(db_path, run["id"])
    return None


def pick_pair(
    db_path: Path,
    *,
    before_id: str | None = None,
    after_id: str | None = None,
    model: str | None = None,
    cwd: str | None = None,
) -> tuple[dict | None, dict | None]:
    if before_id and after_id:
        return load_run(db_path, before_id), load_run(db_path, after_id)
    if after_id:
        after = load_run(db_path, after_id)
        if not after:
            return None, None
        linked = after.get("baseline_id")
        if before_id:
            return load_run(db_path, before_id), after
        if linked:
            return load_run(db_path, linked), after
        return None, after
    if before_id:
        return load_run(db_path, before_id), None

    want_model = model_key(model) if model else None
    want_cwd = str(Path(cwd).expanduser().resolve()) if cwd else None
    after = None
    baseline = None
    for run in _ok_runs(db_path):
        if want_model and model_key(run.get("model") or "") != want_model:
            continue
        if want_cwd and str(run.get("cwd") or "") != want_cwd:
            continue
        if after is None and run.get("arm") == "after":
            after = run
            linked = run.get("baseline_id")
            if linked:
                baseline = load_run(db_path, linked)
        if baseline is None and run.get("arm") == "baseline":
            baseline = load_run(db_path, run["id"]) if run.get("id") else None
        if after and baseline:
            break
    if after and after.get("id"):
        after = load_run(db_path, after["id"])
    return baseline, after


def comparison(
    db_path: Path,
    *,
    before_id: str | None = None,
    after_id: str | None = None,
    model: str | None = None,
    cwd: str | None = None,
) -> dict:
    baseline, after = pick_pair(
        db_path, before_id=before_id, after_id=after_id, model=model, cwd=cwd
    )
    warning = None
    if baseline and after and model_key(baseline.get("model") or "") != model_key(
        after.get("model") or ""
    ):
        warning = "these runs used different models"
    return {
        "baseline": _run_view(baseline) if baseline else None,
        "after": _run_view(after) if after else None,
        "rows": compare_summaries(
            (baseline or {}).get("summary") or {},
            (after or {}).get("summary") or {},
        )
        if baseline and after
        else [],
        "warning": warning,
    }


def _run_view(run: dict | None) -> dict | None:
    if not run:
        return None
    return {
        "id": run["id"],
        "created_at": run["created_at"],
        "finished_at": run.get("finished_at"),
        "arm": run["arm"],
        "baseline_id": run.get("baseline_id"),
        "description": run.get("description") or "",
        "cwd": run["cwd"],
        "model": run["model"],
        "effort": run["effort"],
        "repeats": run["repeats"],
        "status": run["status"],
        "summary": run.get("summary") or summarize_samples(run.get("samples") or []),
    }


def _num(value: float | None, digits: int | None = None) -> str:
    if value is None:
        return "-"
    number = float(value)
    if digits is not None:
        return f"{number:,.{digits}f}"
    if abs(number - round(number)) > 0.05:
        return f"{number:,.1f}"
    return f"{round(number):,}"


def _cell(delta: dict | None, digits: int | None = None) -> str:
    if not delta:
        return "-"
    text = _num(delta.get("after"), digits)
    pct = delta.get("pct")
    if pct is None:
        return text
    sign = "+" if pct > 0 else ""
    return f"{text} ({sign}{round(pct)}%)"


def _align(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows
    )


def _when(run: dict | None) -> str:
    if not run:
        return "not yet"
    stamp = run.get("id") or run.get("created_at") or ""
    note = (run.get("description") or "").strip()
    status = run.get("status") or ""
    bits = [stamp, status]
    if note:
        bits.insert(1, note)
    return "  ".join(b for b in bits if b)


def format_compare_report(state: dict) -> str:
    lines = [f"project  {state.get('cwd') or '.'}"]
    lines.append(f"model    {state.get('model') or '-'}")
    lines.append(f"before   {_when(state.get('baseline'))}")
    lines.append(f"after    {_when(state.get('after'))}")
    if state.get("warning"):
        lines.append(f"note     {state['warning']}")
    opened = state.get("open")
    if opened:
        lines.append(f"paused   {opened.get('id')}  {opened.get('arm')}  {opened.get('status')}")
    headers = ["question", "duration", "input", "output", "cache read", "turns", "cost", "words"]
    keys = [
        ("duration_ms", None),
        ("input_tokens", None),
        ("output_tokens", None),
        ("cache_read_input_tokens", None),
        ("num_turns", None),
        ("cost_usd", 3),
        ("word_count", None),
    ]
    table: list[list[str]] = [headers]
    rows = state.get("rows") or []
    if rows:
        for row in rows:
            table.append(
                [row.get("title") or row.get("topic_id") or ""]
                + [_cell(row.get(key), digits) for key, digits in keys]
            )
    else:
        summary = ((state.get("after") or state.get("baseline") or {}).get("summary") or {})
        for item in summary.values():
            table.append(
                [item.get("title") or item.get("topic_id") or ""]
                + [_num(item.get(key), digits) for key, digits in keys]
            )
    if len(table) == 1:
        lines.append("no completed runs")
    else:
        lines.append("")
        lines.append(_align(table))
    return "\n".join(lines)


def catalog_view() -> list[dict[str, str]]:
    return [dict(item) for item in CATALOG]


def model_label(model: str) -> str:
    return LABELS.get(model, model)


def _sample_keys(conn, run_id: str) -> set[tuple[str, int]]:
    rows = conn.execute(
        "SELECT topic_id, attempt FROM compare_samples WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    return {(row["topic_id"], row["attempt"]) for row in rows}


def run_compare(
    *,
    db_path: Path,
    arm: str,
    cwd: str,
    model: str,
    effort: str,
    repeats: int,
    topics: list[dict],
    description: str,
    baseline_id: str | None = None,
    cli: str = "claude",
    timeout_s: int = 600,
    job_id: str | None = None,
    resume_run_id: str | None = None,
    control=None,
    on_progress: Callable[[dict], None] | None = None,
    invoke: Callable[..., dict] | None = None,
    now: datetime | None = None,
) -> dict:
    if arm not in ARMS:
        raise ValueError(f"arm must be baseline or after, not {arm}")
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if not topics:
        raise ValueError("add at least one topic")
    note = require_note(description) if not resume_run_id else (description or "").strip()
    cwd_path = Path(cwd).expanduser().resolve()
    if not cwd_path.is_dir():
        raise ValueError(f"not a directory: {cwd}")
    agent_model = resolve_agent_model(model)
    runner = invoke or invoke_claude
    total = len(topics) * (1 + repeats)
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with connect(db_path) as conn:
        if resume_run_id:
            row = conn.execute(
                "SELECT * FROM compare_runs WHERE id = ?", (resume_run_id,)
            ).fetchone()
            if not row:
                raise KeyError(resume_run_id)
            run_id = resume_run_id
            stored = dict(row)
            arm = stored["arm"]
            model = stored["model"]
            agent_model = resolve_agent_model(model)
            note = stored.get("description") or note
            baseline_id = stored.get("baseline_id")
            conn.execute(
                "UPDATE compare_runs SET status = 'running', job_id = ? WHERE id = ?",
                (job_id, run_id),
            )
            done_keys = _sample_keys(conn, run_id)
        else:
            if arm == "after" and not baseline_id:
                linked = latest_baseline_for(db_path, model=model, cwd=str(cwd_path))
                baseline_id = linked["id"] if linked else None
            existing = {row["id"] for row in conn.execute("SELECT id FROM compare_runs")}
            run_id = mint_run_id(now, existing=existing)
            conn.execute(
                """
                INSERT INTO compare_runs (
                    id, created_at, arm, baseline_id, description, cwd, model,
                    effort, repeats, status, topics_json, job_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (
                    run_id,
                    stamp,
                    arm,
                    baseline_id,
                    note,
                    str(cwd_path),
                    model,
                    effort,
                    repeats,
                    json.dumps(topics),
                    job_id,
                ),
            )
            done_keys = set()

    done = len(done_keys)
    halt: str | None = None

    def emit(extra: dict | None = None) -> None:
        if on_progress is None:
            return
        payload = {
            "phase": "run",
            "arm": arm,
            "run_id": run_id,
            "model": model,
            "total": total,
            "done": done,
            "remaining": max(0, total - done),
        }
        if extra:
            payload.update(extra)
        on_progress(payload)

    emit()
    try:
        for topic in topics:
            if halt:
                break
            topic_id = topic["id"]
            title = topic.get("title") or topic_id
            prompt = topic["prompt"]
            for attempt in range(1 + repeats):
                if control is not None:
                    halt = control.requested()
                    if halt == "stop":
                        raise JudgeStopped("compare stopped")
                    if halt == "pause":
                        break
                if (topic_id, attempt) in done_keys:
                    continue
                warmup = attempt == 0
                label = f"{title} · {'warmup' if warmup else f'run {attempt}/{repeats}'}"
                emit({"current": label, "topic_id": topic_id})
                error = None
                metrics: dict[str, Any] = {}
                try:
                    metrics = runner(
                        prompt=prompt,
                        cwd=str(cwd_path),
                        model=agent_model,
                        effort=effort,
                        cli=cli,
                        timeout_s=timeout_s,
                        control=control,
                    )
                except JudgeStopped:
                    raise
                except JudgeError as exc:
                    error = str(exc)
                sample_id = f"{run_id}-{topic_id}-{attempt}"
                with connect(db_path) as conn:
                    conn.execute(
                        """
                        INSERT INTO compare_samples (
                            id, run_id, topic_id, topic_title, prompt, attempt, is_warmup,
                            duration_ms, duration_api_ms, num_turns, input_tokens, output_tokens,
                            cache_read_input_tokens, cache_creation_input_tokens, cost_usd,
                            word_count, error, result_excerpt, model_ids
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sample_id,
                            run_id,
                            topic_id,
                            title,
                            prompt,
                            attempt,
                            int(warmup),
                            metrics.get("duration_ms"),
                            metrics.get("duration_api_ms"),
                            metrics.get("num_turns"),
                            metrics.get("input_tokens"),
                            metrics.get("output_tokens"),
                            metrics.get("cache_read_input_tokens"),
                            metrics.get("cache_creation_input_tokens"),
                            metrics.get("cost_usd"),
                            metrics.get("word_count"),
                            error,
                            metrics.get("result_excerpt"),
                            metrics.get("model_ids"),
                        ),
                    )
                done += 1
                emit({"current": label, "topic_id": topic_id, "last_error": error})
            if halt == "pause":
                break
    except JudgeStopped:
        halt = "stop"

    samples = load_samples(db_path, run_id)
    summary = summarize_samples(samples)
    status = "paused" if halt == "pause" else ("error" if halt == "stop" else "ok")
    finished = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE compare_runs SET status = ?, finished_at = ?, summary_json = ?
            WHERE id = ?
            """,
            (status, finished, json.dumps(summary), run_id),
        )
    result = {
        "phase": "paused" if status == "paused" else "done",
        "arm": arm,
        "run_id": run_id,
        "model": model,
        "description": note,
        "baseline_id": baseline_id,
        "total": total,
        "done": done,
        "remaining": max(0, total - done),
        "status": status,
        "summary": summary,
    }
    emit(result)
    return result
