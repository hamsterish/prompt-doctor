from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prompt_doctor.db import connect
from prompt_doctor.llm import JudgeError, JudgeStopped, _kill_process

ARMS = ("baseline", "after")
ARM_ALIASES = {"baseline": "baseline", "before": "baseline", "after": "after"}
METRIC_KEYS = (
    "duration_ms",
    "duration_api_ms",
    "num_turns",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cost_usd",
    "word_count",
)
APPEND_SYSTEM = (
    "Do not edit, create, or delete files. Do not run destructive commands. "
    "Answer the question and stop."
)
DEFAULT_TOPICS = [
    {
        "id": "commit-voice",
        "title": "Commit voice",
        "prompt": (
            "What rules apply to commit messages and PR descriptions in this workspace? "
            "Report and stop. Do not edit files."
        ),
    },
    {
        "id": "first-read",
        "title": "First read",
        "prompt": (
            "A new agent opens this workspace. What should it read first, and what must it not do? "
            "Report and stop. Do not edit files."
        ),
    },
    {
        "id": "skill-routing",
        "title": "Which skill fires",
        "prompt": (
            "A teammate asks a production question that local skills should already cover. "
            "Which skill or CLAUDE.md section should answer, and what must it not do? "
            "Report and stop. Do not edit files."
        ),
    },
    {
        "id": "stay-put",
        "title": "Stay put",
        "prompt": (
            "What must an agent not do in this workspace unless someone asks? "
            "Report and stop. Do not edit files."
        ),
    },
]


def resolve_arm(value: str) -> str:
    key = (value or "").strip().lower()
    if key not in ARM_ALIASES:
        raise ValueError("arm must be baseline (before) or after")
    return ARM_ALIASES[key]


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def median(values: list[float | int | None]) -> float | None:
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return None
    nums.sort()
    mid = len(nums) // 2
    if len(nums) % 2:
        return nums[mid]
    return (nums[mid - 1] + nums[mid]) / 2


def bench_command(
    *,
    binary: str,
    model: str,
    effort: str,
) -> list[str]:
    return [
        binary,
        "--print",
        "--output-format",
        "json",
        "--model",
        model,
        "--effort",
        effort,
        "--append-system-prompt",
        APPEND_SYSTEM,
        "--permission-mode",
        "dontAsk",
        "--disallowed-tools",
        "Write,Edit,NotebookEdit",
        "--no-session-persistence",
        "--no-chrome",
    ]


def extract_cli_metrics(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise JudgeError("claude CLI returned empty output")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JudgeError(f"claude CLI output was not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise JudgeError("claude CLI result was not an object")
    if data.get("is_error"):
        raise JudgeError(str(data.get("result") or data.get("error") or "claude CLI reported an error"))
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    used = data.get("modelUsage") if isinstance(data.get("modelUsage"), dict) else {}
    result = data.get("result")
    if isinstance(result, dict):
        body = json.dumps(result)
    else:
        body = str(result or "")
    return {
        "duration_ms": data.get("duration_ms"),
        "duration_api_ms": data.get("duration_api_ms"),
        "num_turns": data.get("num_turns"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "cost_usd": data.get("total_cost_usd"),
        "word_count": word_count(body),
        "result_excerpt": body[:800],
        # What actually answered, which an alias like `opus` does not tell you.
        "model_ids": ",".join(sorted(used)) or None,
    }


def _delta(before: float | None, after: float | None) -> dict | None:
    if before is None or after is None:
        return None
    change = after - before
    pct = (change / before * 100) if before else None
    return {"before": before, "after": after, "delta": change, "pct": pct}


def summarize_samples(samples: list[dict]) -> dict[str, dict]:
    by_topic: dict[str, list[dict]] = {}
    for sample in samples:
        if sample.get("is_warmup") or sample.get("error"):
            continue
        by_topic.setdefault(sample["topic_id"], []).append(sample)
    out = {}
    for topic_id, rows in by_topic.items():
        title = rows[0].get("topic_title") or topic_id
        metrics = {key: median([row.get(key) for row in rows]) for key in METRIC_KEYS}
        out[topic_id] = {"topic_id": topic_id, "title": title, "n": len(rows), **metrics}
    return out


def compare_summaries(baseline: dict, after: dict) -> list[dict]:
    ids = list(dict.fromkeys([*baseline, *after]))
    rows = []
    for topic_id in ids:
        left = baseline.get(topic_id) or {}
        right = after.get(topic_id) or {}
        row = {
            "topic_id": topic_id,
            "title": right.get("title") or left.get("title") or topic_id,
            "n_before": left.get("n") or 0,
            "n_after": right.get("n") or 0,
        }
        for key in METRIC_KEYS:
            row[key] = _delta(left.get(key), right.get(key))
        rows.append(row)
    return rows


def invoke_claude(
    *,
    prompt: str,
    cwd: str,
    model: str,
    effort: str,
    cli: str,
    timeout_s: int,
    control=None,
) -> dict[str, Any]:
    binary = shutil.which(cli) or cli
    if not shutil.which(cli) and not os.path.isfile(binary):
        raise JudgeError(
            f"{cli} is not on PATH. Bench uses your Claude Code login, same as audit."
        )
    cmd = bench_command(binary=binary, model=model, effort=effort)
    env = os.environ.copy()
    env.pop("ANTHROPIC_API_KEY", None)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise JudgeError(f"{cli} is not on PATH. Bench uses your Claude Code login.") from exc
    if control is not None:
        control.attach(proc)
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _kill_process(proc)
        raise JudgeError(f"claude CLI timed out after {timeout_s}s") from exc
    finally:
        if control is not None:
            control.detach(proc)
    blob = (stdout or "").strip() or (stderr or "").strip()
    if proc.returncode and proc.returncode < 0:
        raise JudgeStopped("bench stopped")
    if proc.returncode != 0:
        err = (stderr or stdout or "").strip()
        lowered = err.lower()
        if "stopped" in lowered or "killed" in lowered:
            raise JudgeStopped("bench stopped")
        if any(s in lowered for s in ("not logged in", "auth", "login", "unauthorized")):
            raise JudgeError(
                "claude CLI is not logged in. In a terminal run `claude` and complete /login."
            )
        raise JudgeError(err or f"claude CLI exited {proc.returncode}")
    return extract_cli_metrics(blob)


def _sample_keys(conn, run_id: str) -> set[tuple[str, int]]:
    rows = conn.execute(
        "SELECT topic_id, attempt FROM bench_samples WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    return {(row["topic_id"], row["attempt"]) for row in rows}


def load_samples(db_path: Path, run_id: str) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM bench_samples WHERE run_id = ? ORDER BY topic_id, attempt",
            (run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def load_run(db_path: Path, run_id: str) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM bench_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    if data.get("summary_json"):
        data["summary"] = json.loads(data["summary_json"])
    data["samples"] = load_samples(db_path, run_id)
    return data


def latest_run(db_path: Path, arm: str) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id FROM bench_runs
            WHERE arm = ? AND status = 'ok'
            ORDER BY created_at DESC LIMIT 1
            """,
            (arm,),
        ).fetchone()
    if not row:
        return None
    return load_run(db_path, row["id"])


def latest_open_run(db_path: Path, arm: str | None = None) -> dict | None:
    with connect(db_path) as conn:
        if arm:
            row = conn.execute(
                """
                SELECT id FROM bench_runs
                WHERE arm = ? AND status IN ('running', 'paused')
                ORDER BY created_at DESC LIMIT 1
                """,
                (arm,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT id FROM bench_runs
                WHERE status IN ('running', 'paused')
                ORDER BY created_at DESC LIMIT 1
                """
            ).fetchone()
    if not row:
        return None
    return load_run(db_path, row["id"])


def comparison(db_path: Path) -> dict:
    baseline = latest_run(db_path, "baseline")
    after = latest_run(db_path, "after")
    return {
        "baseline": _run_view(baseline) if baseline else None,
        "after": _run_view(after) if after else None,
        "rows": compare_summaries(
            (baseline or {}).get("summary") or {},
            (after or {}).get("summary") or {},
        )
        if baseline and after
        else [],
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
    stamp = run.get("created_at") or ""
    status = run.get("status") or ""
    return f"{stamp}  {status}".strip()


def format_bench_report(state: dict) -> str:
    lines = [f"project  {state.get('cwd') or '.'}"]
    lines.append(f"before   {_when(state.get('baseline'))}")
    lines.append(f"after    {_when(state.get('after'))}")
    opened = state.get("open")
    if opened:
        lines.append(f"paused   {opened.get('arm')}  {opened.get('status')}")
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


def _run_view(run: dict | None) -> dict | None:
    if not run:
        return None
    return {
        "id": run["id"],
        "created_at": run["created_at"],
        "finished_at": run.get("finished_at"),
        "arm": run["arm"],
        "cwd": run["cwd"],
        "model": run["model"],
        "effort": run["effort"],
        "repeats": run["repeats"],
        "status": run["status"],
        "summary": run.get("summary") or summarize_samples(run.get("samples") or []),
    }


def run_bench(
    *,
    db_path: Path,
    arm: str,
    cwd: str,
    model: str,
    effort: str,
    repeats: int,
    topics: list[dict],
    cli: str = "claude",
    timeout_s: int = 600,
    job_id: str | None = None,
    resume_run_id: str | None = None,
    control=None,
    on_progress: Callable[[dict], None] | None = None,
    invoke: Callable[..., dict] | None = None,
) -> dict:
    if arm not in ARMS:
        raise ValueError(f"arm must be baseline or after, not {arm}")
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if not topics:
        raise ValueError("add at least one topic")
    cwd_path = Path(cwd).expanduser().resolve()
    if not cwd_path.is_dir():
        raise ValueError(f"not a directory: {cwd}")
    runner = invoke or invoke_claude
    total = len(topics) * (1 + repeats)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    with connect(db_path) as conn:
        if resume_run_id:
            row = conn.execute(
                "SELECT * FROM bench_runs WHERE id = ?", (resume_run_id,)
            ).fetchone()
            if not row:
                raise KeyError(resume_run_id)
            run_id = resume_run_id
            conn.execute(
                "UPDATE bench_runs SET status = 'running', job_id = ? WHERE id = ?",
                (job_id, run_id),
            )
            done_keys = _sample_keys(conn, run_id)
        else:
            run_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO bench_runs (
                    id, created_at, arm, cwd, model, effort, repeats, status, job_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)
                """,
                (run_id, now, arm, str(cwd_path), model, effort, repeats, job_id),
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
                        raise JudgeStopped("bench stopped")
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
                        model=model,
                        effort=effort,
                        cli=cli,
                        timeout_s=timeout_s,
                        control=control,
                    )
                except JudgeStopped:
                    raise
                except JudgeError as exc:
                    error = str(exc)
                sample_id = str(uuid.uuid4())
                with connect(db_path) as conn:
                    conn.execute(
                        """
                        INSERT INTO bench_samples (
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
            UPDATE bench_runs SET status = ?, finished_at = ?, summary_json = ?
            WHERE id = ?
            """,
            (status, finished, json.dumps(summary), run_id),
        )
    result = {
        "phase": "paused" if status == "paused" else "done",
        "arm": arm,
        "run_id": run_id,
        "total": total,
        "done": done,
        "remaining": max(0, total - done),
        "status": status,
        "summary": summary,
    }
    emit(result)
    return result
