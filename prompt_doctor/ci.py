"""`pd ci` — read-only prompt-doctor gate over a diff's changed files.

Scans only the files a diff touched (never the whole tree), never writes to
them, and never touches `apply.py`. Exit code carries the verdict: 0 clean,
2 a finding at/above --fail-on, 1 an operational failure (git, judge, config,
timeout) so CI can tell "your prompt has a problem" apart from "the judge is
unreachable". A finding at/above --fail-on wins over a per-file error — one
flaky judge call must not hide a real regression another file found behind
exit 1 — so 2 beats 1, which only fires when nothing scored high enough and
at least one file didn't finish scoring.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from prompt_doctor.audit import audit_artifact, merge_findings
from prompt_doctor.config import Settings
from prompt_doctor.duplicates import deterministic_findings
from prompt_doctor.graph import extract_graph_prompts
from prompt_doctor.llm import Judge, _kill_process
from prompt_doctor.models import normalize_enabled, resolve_target_model
from prompt_doctor.scan import KIND_GRAPH, KIND_PROMPT, PROMPT_BEARING_KINDS, classify

DEFAULT_MAX_FILES = 25
DEFAULT_JOBS = 4
SEVERITY_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
FAIL_ON_LEVELS = ("high", "medium", "low", "never")
FORMATS = ("text", "json", "github")
# A file named via --changed-file is text content the caller already decided
# to hand us; --base-ref auto-discovery stays conservative (classify() only).
TEXT_ISH_SUFFIXES = {".md", ".mdc", ".txt"}
# Sentinel `model` value for a finding whose `models` tag covers every
# currently-targeted model — i.e. a model-independent rule (all deterministic
# findings; an LLM finding only when it genuinely applies to every target).
# Emitted once instead of fanned out, so a model-independent finding does not
# print once per enabled target model.
MODEL_ALL = "all"


class CiError(RuntimeError):
    """Operational failure — git, judge, or config. Maps to exit 1."""


@dataclass
class CiUnit:
    path: str
    rule_kind: str
    text: str
    json_path: str | None = None
    # Physical line in the file on disk where this unit's content lives —
    # only meaningful (and only ever non-1) for a graph unit, where it's the
    # node's prompt/systemPrompt key line. Non-graph units keep the default
    # and use per-quote lookup against the file text instead (see
    # `_findings_from_raw`).
    line: int = 1


@dataclass
class CiFinding:
    path: str
    rule_id: str
    severity: str
    message: str
    model: str
    json_path: str | None = None
    line: int = 1

    def to_dict(self) -> dict:
        out = {
            "path": self.path,
            "rule": self.rule_id,
            "severity": self.severity,
            "model": self.model,
            "message": self.message,
            "line": self.line,
        }
        if self.json_path:
            out["jsonPath"] = self.json_path
        return out


@dataclass
class CiReport:
    target_models: list[str] = field(default_factory=list)
    scanned_files: list[str] = field(default_factory=list)
    findings: list[CiFinding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    exit_code: int = 0
    elapsed_s: float = 0.0

    def by_severity(self) -> dict[str, int]:
        out = {"high": 0, "medium": 0, "low": 0}
        for finding in self.findings:
            if finding.severity in out:
                out[finding.severity] += 1
        return out

    def to_json_dict(self) -> dict:
        return {
            "version": 1,
            "targetModels": list(self.target_models),
            "files": list(self.scanned_files),
            "findings": [f.to_dict() for f in self.findings],
            "warnings": list(self.warnings),
            "errors": list(self.errors),
            "summary": {
                "scanned": len(self.scanned_files),
                "findings": len(self.findings),
                "bySeverity": self.by_severity(),
            },
        }


def resolve_changed_files(
    *,
    base_ref: str | None,
    head_ref: str | None,
    changed_files: list[str] | None,
    cwd: str | None = None,
) -> list[str]:
    if changed_files:
        seen: set[str] = set()
        out = []
        for raw in changed_files:
            cleaned = raw.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out
    if not base_ref:
        raise CiError(
            "pass --base-ref (with optional --head-ref) or one or more --changed-file"
        )
    head = head_ref or "HEAD"
    try:
        proc = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=ACMR", f"{base_ref}...{head}"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CiError(f"git diff failed: {exc}") from exc
    if proc.returncode != 0:
        raise CiError(f"git diff failed: {(proc.stderr or proc.stdout).strip()}")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def resolve_target_models(raw_ids: list[str] | None, *, settings: Settings) -> list[str]:
    if not raw_ids:
        return settings.enabled_models()
    resolved = [resolve_target_model(raw) for raw in raw_ids]
    return normalize_enabled(resolved, strict=True)


def _line_number(file_text: str, quote: str) -> int:
    if not quote:
        return 1
    pos = file_text.find(quote)
    if pos < 0:
        return 1
    return file_text.count("\n", 0, pos) + 1


def _resolve_kind(path: Path, *, explicit: bool) -> str | None:
    """The kind classify() assigns, or — for an explicitly named changed file
    only — KIND_PROMPT for a plain text-ish file classify() does not recognise
    (e.g. a `core/*.md` file that isn't CLAUDE.md/SKILL.md/etc). A file
    discovered via --base-ref stays classify()-only: auto-discovery must not
    guess at content a human did not point at directly.
    """
    kind = classify(path)
    if kind is not None:
        return kind
    if explicit and path.is_file() and path.suffix.lower() in TEXT_ISH_SUFFIXES:
        return KIND_PROMPT
    return None


def _load_units(
    paths: list[str], *, root: Path, errors: list[str], kind_by_path: dict[str, str]
) -> list[CiUnit]:
    units: list[CiUnit] = []
    for rel in paths:
        path = Path(rel) if Path(rel).is_absolute() else root / rel
        if not path.is_file():
            continue
        kind = kind_by_path.get(rel)
        if kind == KIND_GRAPH:
            raw = path.read_text(errors="replace")
            try:
                data = json.loads(raw)
            except ValueError as exc:
                errors.append(f"{rel}: could not parse graph JSON ({exc})")
                continue
            for item in extract_graph_prompts(data, raw):
                # No rule in house.yaml/seed.yaml is scoped to kind "graph" —
                # tagging graph-extracted text as KIND_PROMPT is what makes
                # the existing prompt rules actually apply to it. Tagging it
                # "graph" would silently audit it against zero rules.
                units.append(
                    CiUnit(
                        path=rel,
                        rule_kind=KIND_PROMPT,
                        text=item["text"],
                        json_path=item["json_path"],
                        line=item["line"],
                    )
                )
        elif kind is not None:
            units.append(
                CiUnit(path=rel, rule_kind=kind, text=path.read_text(errors="replace"))
            )
    return units


def _findings_from_raw(
    unit: CiUnit, raw_findings: list[dict], *, file_text: str, all_model_ids: list[str]
) -> list[CiFinding]:
    out: list[CiFinding] = []
    all_ids = set(all_model_ids)
    for raw in raw_findings:
        title = (raw.get("title") or "").strip()
        why = (raw.get("why") or "").strip()
        if title and why:
            message = f"{title}: {why}"
        else:
            message = title or why or str(raw.get("rule_id") or "")
        quote = raw.get("old_text") or ""
        # A graph unit's `old_text` quote comes from unit.text (the decoded
        # prompt string), not from file_text (the raw JSON) — searching for
        # it there would need the quote to survive JSON escaping, which a
        # multi-line or quote-containing quote never does. unit.line is the
        # node's own prompt-key line, precomputed against the raw JSON by
        # extract_graph_prompts() — every finding on one extracted prompt
        # shares it, correctly, since that whole prompt lives on one line of
        # the file. Non-graph units still get true per-quote lookup.
        line = unit.line if unit.json_path else _line_number(file_text, quote)
        rule_id = str(raw.get("rule_id") or "")
        severity = str(raw.get("severity") or "low")
        models = raw.get("models") or []
        model_set = set(models)
        if len(all_ids) > 1 and model_set and model_set == all_ids:
            # Model-independent: the finding applies identically to every
            # currently-targeted model (always true for deterministic
            # findings) — one row, not one per model.
            out.append(
                CiFinding(
                    path=unit.path,
                    rule_id=rule_id,
                    severity=severity,
                    message=message,
                    model=MODEL_ALL,
                    json_path=unit.json_path,
                    line=line,
                )
            )
        else:
            for model in models:
                out.append(
                    CiFinding(
                        path=unit.path,
                        rule_id=rule_id,
                        severity=severity,
                        message=message,
                        model=model,
                        json_path=unit.json_path,
                        line=line,
                    )
                )
    return out


def build_judge_factory(
    settings: Settings,
    *,
    effort: str | None = None,
    remaining_s: Callable[[], float | None] | None = None,
) -> Callable[[], Judge]:
    """Ci profile: worker_model does the scoring, no orchestrator/verify pass."""

    def factory() -> Judge:
        timeout_s = settings.judge.timeout_s
        if remaining_s is not None:
            budget = remaining_s()
            if budget is not None:
                if budget <= 0:
                    raise CiError("timeout budget exhausted before starting a judge call")
                timeout_s = max(1, min(timeout_s, int(budget)))
        return Judge(
            backend=settings.judge.backend,
            model=settings.judge.worker_model,
            effort=effort or settings.judge.effort,
            max_tokens=settings.judge.max_tokens,
            cli=settings.judge.cli,
            cwd=str(settings.data_path()),
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
            timeout_s=timeout_s,
            api_model_aliases=settings.judge.api_models,
        )

    return factory


class _KillSwitch:
    """Per-unit twin of the FastAPI server's `JobControl` (service.py):
    same attach/detach-on-Popen protocol `Judge` already calls into, kept
    local so ci.py never imports service.py (and, transitively, apply.py —
    a gate this module must not depend on). One instance per in-flight
    judge call, not one shared across the pool: `run_ci` audits several
    units concurrently, and a single shared `_proc` slot would only ever
    remember the most recent attach.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc = None
        self._stop = False

    def request_stop(self) -> bool:
        """Kill the attached subprocess, if any, right now. Returns whether
        there was one to kill — False means either the call already
        finished, hasn't spawned a subprocess yet (the `_stop` flag still
        makes `attach` kill it the instant it does), or the backend has no
        subprocess at all (the `api` backend's judge is bounded by the SDK
        request timeout instead, not by this).
        """
        with self._lock:
            self._stop = True
            proc = self._proc
        if proc is None:
            return False
        _kill_process(proc)
        return True

    def attach(self, proc) -> None:
        with self._lock:
            self._proc = proc
            stop = self._stop
        if stop:
            _kill_process(proc)

    def detach(self, proc) -> None:
        with self._lock:
            if self._proc is proc:
                self._proc = None


def _audit_unit(
    judge_factory: Callable[[], Judge],
    unit: CiUnit,
    *,
    pack: dict,
    model_ids: list[str],
    det: list[dict],
    control: _KillSwitch | None = None,
) -> list[dict]:
    judge = judge_factory()
    if control is not None:
        judge.control = control
    payload = audit_artifact(
        judge,
        artifact={"id": unit.path, "kind": unit.rule_kind, "name": unit.path, "path": unit.path},
        text=unit.text,
        pack=pack,
        catalog="",
        deterministic=det,
        model_ids=model_ids,
    )
    return merge_findings(det, payload.get("findings") or [])


def run_ci(
    settings: Settings,
    *,
    pack: dict,
    base_ref: str | None = None,
    head_ref: str | None = None,
    changed_files: list[str] | None = None,
    target_models: list[str] | None = None,
    include_kinds: list[str] | None = None,
    deterministic_only: bool = False,
    jobs: int = DEFAULT_JOBS,
    fail_on: str = "high",
    max_files: int = DEFAULT_MAX_FILES,
    timeout_s: float | None = None,
    judge_factory: Callable[[], Judge] | None = None,
    cwd: str | None = None,
) -> CiReport:
    started = time.monotonic()
    warnings: list[str] = []
    errors: list[str] = []

    try:
        raw_paths = resolve_changed_files(
            base_ref=base_ref, head_ref=head_ref, changed_files=changed_files, cwd=cwd
        )
        models = resolve_target_models(target_models, settings=settings)
        if include_kinds:
            unknown_kinds = [k for k in include_kinds if k not in PROMPT_BEARING_KINDS]
            if unknown_kinds:
                raise CiError(
                    f"unknown --include-kind: {', '.join(unknown_kinds)}. "
                    f"valid: {', '.join(PROMPT_BEARING_KINDS)}"
                )
            allowed_kinds = frozenset(include_kinds)
        else:
            allowed_kinds = frozenset(PROMPT_BEARING_KINDS)
    except (CiError, ValueError) as exc:
        return CiReport(errors=[str(exc)], exit_code=1, elapsed_s=time.monotonic() - started)

    root = Path(cwd) if cwd else Path.cwd()
    explicit_files = bool(changed_files)
    kind_by_path: dict[str, str] = {}
    prompt_bearing: list[str] = []
    for rel in raw_paths:
        kind = _resolve_kind(_resolve(root, rel), explicit=explicit_files)
        if kind is not None and kind in allowed_kinds:
            kind_by_path[rel] = kind
            prompt_bearing.append(rel)

    if len(prompt_bearing) > max_files:
        warnings.append(
            f"{len(prompt_bearing)} prompt-bearing files changed; scanning only the first "
            f"{max_files} (--max-files {max_files})"
        )
        prompt_bearing = prompt_bearing[:max_files]

    units = _load_units(prompt_bearing, root=root, errors=errors, kind_by_path=kind_by_path)
    findings: list[CiFinding] = []
    file_text_cache: dict[str, str] = {}

    def file_text(unit: CiUnit) -> str:
        cached = file_text_cache.get(unit.path)
        if cached is not None:
            return cached
        text = _resolve(root, unit.path).read_text(errors="replace")
        file_text_cache[unit.path] = text
        return text

    det_by_unit: dict[int, list[dict]] = {}
    for unit in units:
        det_by_unit[id(unit)] = deterministic_findings(
            {"id": unit.path, "kind": unit.rule_kind}, unit.text, [], model_ids=models
        )

    if deterministic_only:
        for unit in units:
            raw = merge_findings(det_by_unit[id(unit)])
            findings.extend(
                _findings_from_raw(unit, raw, file_text=file_text(unit), all_model_ids=models)
            )
    elif units:
        if judge_factory is None:
            errors.append("no judge available: configure judge.backend or pass --deterministic-only")
        else:
            switch_by_unit: dict[int, _KillSwitch] = {id(unit): _KillSwitch() for unit in units}
            with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
                future_map = {
                    pool.submit(
                        _audit_unit,
                        judge_factory,
                        unit,
                        pack=pack,
                        model_ids=models,
                        det=det_by_unit[id(unit)],
                        control=switch_by_unit[id(unit)],
                    ): unit
                    for unit in units
                }
                try:
                    for future in as_completed(future_map, timeout=timeout_s):
                        unit = future_map[future]
                        try:
                            raw = future.result()
                        except Exception as exc:  # noqa: BLE001 - any per-file failure is operational
                            errors.append(f"{unit.path}: {exc}")
                            continue
                        findings.extend(
                            _findings_from_raw(
                                unit, raw, file_text=file_text(unit), all_model_ids=models
                            )
                        )
                except TimeoutError:
                    # `pool.shutdown(wait=True)` — the `with` block's implicit
                    # exit — joins every worker thread, including one still
                    # blocked inside a judge call. Left alone, `run_ci` would
                    # hang past the deadline this very error reports having
                    # hit. Cancel what never started, then actively kill what
                    # did, so those threads unblock and the join is prompt.
                    pending = [(f, future_map[f]) for f in future_map if not f.done()]
                    pool.shutdown(wait=False, cancel_futures=True)
                    cancelled: list[str] = []
                    killed: list[str] = []
                    draining: list[str] = []
                    for future, unit in pending:
                        if future.cancelled():
                            cancelled.append(unit.path)
                        elif switch_by_unit[id(unit)].request_stop():
                            killed.append(unit.path)
                        else:
                            draining.append(unit.path)
                    unfinished = sorted(cancelled + killed + draining)
                    detail = []
                    if killed:
                        detail.append(
                            "killed in-flight, subprocess terminated: " + ", ".join(sorted(killed))
                        )
                    if draining:
                        detail.append(
                            "still draining, in-flight with no subprocess to kill "
                            "(e.g. the api backend, bounded only by its own request "
                            "timeout): " + ", ".join(sorted(draining))
                        )
                    if cancelled:
                        detail.append(
                            "cancelled, queued but never started: " + ", ".join(sorted(cancelled))
                        )
                    errors.append(
                        f"exceeded --timeout-s {timeout_s}s; {len(unfinished)} file(s) unscored: "
                        + ", ".join(unfinished)
                        + ("; " + "; ".join(detail) if detail else "")
                    )

    findings.sort(key=lambda f: (f.path, f.rule_id, f.model, f.json_path or ""))

    # Findings at/above --fail-on win over operational errors: one flaky
    # judge call among many files must not hide a genuine regression another
    # file found behind exit 1 (retry-or-ignore territory for most callers).
    # Only when nothing scored high enough does an error demote the exit
    # code from clean (0) to "scoring didn't complete" (1) — we must never
    # report exit 0 when some file errored and nothing proves the rest clean.
    if fail_on != "never" and _at_or_above(findings, fail_on):
        exit_code = 2
        if errors:
            warnings.append(
                f"{len(errors)} file(s) errored during scoring and are not reflected in "
                f"these findings, despite the exit 2: {'; '.join(errors)}"
            )
    elif errors:
        exit_code = 1
    else:
        exit_code = 0

    return CiReport(
        target_models=models,
        scanned_files=prompt_bearing,
        findings=findings,
        warnings=warnings,
        errors=errors,
        exit_code=exit_code,
        elapsed_s=time.monotonic() - started,
    )


def _resolve(root: Path, rel: str) -> Path:
    path = Path(rel)
    return path if path.is_absolute() else root / rel


def _at_or_above(findings: list[CiFinding], fail_on: str) -> bool:
    threshold = SEVERITY_RANK.get(fail_on, SEVERITY_RANK["high"])
    return any(SEVERITY_RANK.get(f.severity, 0) >= threshold for f in findings)


def format_text(report: CiReport) -> list[str]:
    lines = [
        (
            f"scanned {len(report.scanned_files)} file(s)  "
            f"target models: {', '.join(report.target_models) or 'none'}"
        )
    ]
    for f in report.findings:
        where = f"{f.path}:{f.json_path}" if f.json_path else f.path
        lines.append(f"[{f.severity}] {where}  {f.rule_id}  ({f.model})  {f.message}")
    by_sev = report.by_severity()
    lines.append(
        f"{len(report.findings)} finding(s)  "
        f"high={by_sev['high']} medium={by_sev['medium']} low={by_sev['low']}"
    )
    return lines


def _escape_workflow_message(value: str) -> str:
    """Escape the part of a workflow command after `::` per GitHub's rules.
    `%` must go first — escaping it after `\r`/`\n` would re-escape the
    `%0D`/`%0A` this function just inserted.
    """
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_workflow_property(value: str) -> str:
    """Escape a workflow command property value (`file=`, `line=`, `title=`,
    etc). Same substitutions as the message, plus `:` and `,` — the two
    characters that delimit the property list itself, so a path containing
    either would otherwise split it. `%` still goes first.
    """
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def format_github(report: CiReport, *, fail_on: str) -> list[str]:
    threshold = SEVERITY_RANK.get(fail_on, SEVERITY_RANK["high"])
    lines = []
    for f in report.findings:
        blocking = fail_on != "never" and SEVERITY_RANK.get(f.severity, 0) >= threshold
        level = "error" if blocking else "warning"
        path = _escape_workflow_property(f.path)
        line = _escape_workflow_property(str(f.line))
        message = _escape_workflow_message(f"{f.rule_id} {f.message}")
        lines.append(f"::{level} file={path},line={line}::{message}")
    return lines
