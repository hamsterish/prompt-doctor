from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from prompt_doctor.apply import apply_finding, skip_finding, undo_finding
from prompt_doctor.apply import apply_many as apply_findings
from prompt_doctor.audit import (
    audit_artifact,
    merge_findings,
    needs_verify,
    persist_audit,
    verify_audit,
)
from prompt_doctor.bench import comparison, latest_open_run
from prompt_doctor.bench import run_bench as execute_bench
from prompt_doctor.compare import comparison as compare_pair
from prompt_doctor.compare import latest_open_run as latest_open_compare
from prompt_doctor.compare import run_compare as execute_compare
from prompt_doctor.config import Settings, expand, resolved_spots
from prompt_doctor.config import persist_bench as write_bench
from prompt_doctor.config import persist_compare as write_compare
from prompt_doctor.db import connect, init_db, row_to_dict
from prompt_doctor.diffing import line_diff
from prompt_doctor.duplicates import catalog_row, deterministic_findings, sibling_catalog
from prompt_doctor.llm import Judge, JudgeError, JudgeStopped
from prompt_doctor.models import view as models_view
from prompt_doctor.ruleset import build_pack, dump_pack, load_pack, load_seed_pack, save_pack_files
from prompt_doctor.scan import (
    Artifact,
    content_hash,
    in_scope,
    place_label,
    scan_spots,
    scoped_scan_spots,
)

log = logging.getLogger(__name__)
_CONTROLS: dict[str, JobControl] = {}
_CONTROLS_LOCK = threading.Lock()
CLAUDE_JOBS = frozenset({"audit", "bench", "topics", "compare"})


class JobBusy(RuntimeError):
    pass


class JobControl:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._action: str | None = None
        self._proc = None

    def request(self, action: str) -> None:
        from prompt_doctor.llm import _kill_process

        with self._lock:
            if self._action != "stop":
                self._action = action
            proc = self._proc if action == "stop" else None
        if proc is not None:
            _kill_process(proc)

    def requested(self) -> str | None:
        with self._lock:
            return self._action

    def attach(self, proc) -> None:
        from prompt_doctor.llm import _kill_process

        with self._lock:
            self._proc = proc
            stop = self._action == "stop"
        if stop:
            _kill_process(proc)

    def detach(self, proc) -> None:
        with self._lock:
            if self._proc is proc:
                self._proc = None


def register_control(job_id: str) -> JobControl:
    control = JobControl()
    with _CONTROLS_LOCK:
        _CONTROLS[job_id] = control
    return control


def unregister_control(job_id: str) -> None:
    with _CONTROLS_LOCK:
        _CONTROLS.pop(job_id, None)


def get_control(job_id: str) -> JobControl | None:
    with _CONTROLS_LOCK:
        return _CONTROLS.get(job_id)


def iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_db(settings: Settings) -> Path:
    path = settings.db_path()
    init_db(path)
    return path


def make_judge(settings: Settings) -> Judge:
    """Orchestrator (Opus) — ingest compile and flagged verification."""
    return Judge(
        backend=settings.judge.backend,
        model=settings.judge.model,
        effort=settings.judge.verify_effort,
        max_tokens=settings.judge.max_tokens,
        cli=settings.judge.cli,
        cwd=str(settings.data_path()),
        api_key=settings.anthropic_api_key,
        base_url=settings.anthropic_base_url,
        timeout_s=settings.judge.timeout_s,
        api_model_aliases=settings.judge.api_models,
    )


def make_worker(settings: Settings) -> Judge:
    """Per-file auditor (Sonnet)."""
    return Judge(
        backend=settings.judge.backend,
        model=settings.judge.worker_model,
        effort=settings.judge.effort,
        max_tokens=settings.judge.max_tokens,
        cli=settings.judge.cli,
        cwd=str(settings.data_path()),
        api_key=settings.anthropic_api_key,
        base_url=settings.anthropic_base_url,
        timeout_s=settings.judge.timeout_s,
        api_model_aliases=settings.judge.api_models,
    )


def scan_jobs(settings: Settings) -> list[tuple[Path, frozenset[str]]]:
    spots = [
        (expand(s.path), frozenset(s.kinds))
        for s in resolved_spots(settings.scan)
        if s.kinds
    ]
    scopes = settings.scope_paths()
    if not scopes:
        return spots
    return scoped_scan_spots(spots, scopes)


def scan_paths(settings: Settings) -> list[Path]:
    return [path for path, _kinds in scan_jobs(settings)]


def upsert_scan(settings: Settings) -> dict:
    db_path = ensure_db(settings)
    artifacts = scan_spots(scan_jobs(settings), exclude_globs=settings.scan.excludes)
    now = iso_now()
    with connect(db_path) as conn:
        seen = set()
        for art in artifacts:
            seen.add(art.id)
            text = art.path.read_text(errors="replace")
            conn.execute(
                """
                INSERT INTO artifacts (id, kind, path, name, content_hash, last_scanned_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    kind = excluded.kind,
                    path = excluded.path,
                    name = excluded.name,
                    content_hash = excluded.content_hash,
                    last_scanned_at = excluded.last_scanned_at
                """,
                (art.id, art.kind, str(art.path), art.name, content_hash(text), now),
            )
        # keep missing files around so old findings still render; mark by leaving them
    return {"count": len(artifacts), "kinds": _count_kinds(artifacts)}


def _count_kinds(artifacts: list[Artifact]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for art in artifacts:
        counts[art.kind] = counts.get(art.kind, 0) + 1
    return counts


def active_pack(settings: Settings) -> dict:
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT yaml FROM rule_packs WHERE is_active = 1 ORDER BY fetched_at DESC LIMIT 1"
        ).fetchone()
    if row:
        return load_pack(row["yaml"])
    pack = load_seed_pack()
    from prompt_doctor.ingest import merge_pack, week_id
    from prompt_doctor.ruleset import load_house_rules

    house = load_house_rules()

    merged = merge_pack(
        vendor_rules=[r for r in pack.get("rules", []) if not str(r.get("id", "")).startswith("house/")],
        house_rules=house,
        pack_id=pack.get("pack_id") or week_id(),
        sources=pack.get("sources") or [],
    )
    store_pack(settings, merged)
    return merged


def store_pack(settings: Settings, pack: dict) -> str:
    db_path = ensure_db(settings)
    save_pack_files(settings, pack)
    yaml_text = dump_pack(pack)
    pack_id = pack["pack_id"]
    with connect(db_path) as conn:
        conn.execute("UPDATE rule_packs SET is_active = 0")
        conn.execute(
            """
            INSERT INTO rule_packs (id, fetched_at, sources_json, yaml, is_active)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(id) DO UPDATE SET
                fetched_at = excluded.fetched_at,
                sources_json = excluded.sources_json,
                yaml = excluded.yaml,
                is_active = 1
            """,
            (pack_id, pack.get("fetched_at"), json.dumps(pack.get("sources") or []), yaml_text),
        )
    return pack_id


def run_ingest(settings: Settings, *, use_network: bool = True) -> dict:
    judge = None
    if use_network:
        judge = make_judge(settings)
    pack = build_pack(settings, use_network=use_network, judge=judge)
    pack_id = store_pack(settings, pack)
    return {
        "pack_id": pack_id,
        "rule_count": len(pack.get("rules") or []),
        "sources": pack.get("sources") or [],
    }


def artifacts_present(settings: Settings) -> list[dict]:
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM artifacts ORDER BY kind, name").fetchall()
    out = []
    for row in rows:
        item = row_to_dict(row)
        if not artifact_in_scope(item["path"], settings):
            continue
        if not Path(item["path"]).exists():
            continue
        out.append(item)
    return out


def open_or_skipped_in_scope(settings: Settings) -> bool:
    pack_id = active_pack(settings)["pack_id"]
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT a.path
            FROM findings f
            JOIN artifacts a ON a.id = f.artifact_id
            JOIN audits u ON u.id = f.audit_id
            WHERE f.status IN ('pending', 'snoozed', 'skipped')
              AND u.pack_id = ?
            """,
            (pack_id,),
        ).fetchall()
    return any(artifact_in_scope(row["path"], settings) for row in rows)


def artifacts_needing_audit(
    settings: Settings,
    *,
    force: bool = False,
    only_ids: set[str] | None = None,
    resume: bool = False,
) -> list[dict]:
    pack = active_pack(settings)
    pack_id = pack["pack_id"]
    hold = (
        only_ids is None
        and not force
        and (resume or open_or_skipped_in_scope(settings))
    )
    out = []
    for item in artifacts_present(settings):
        if only_ids is not None and item["id"] not in only_ids:
            continue
        if hold and item.get("last_pack_id") == pack_id:
            continue
        path = Path(item["path"])
        item["text"] = path.read_text(errors="replace")
        out.append(item)
    return out


def _kind_counts(items: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        kind = item.get("kind") or "other"
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def run_audit(
    settings: Settings,
    *,
    force: bool = False,
    artifact_ids: list[str] | None = None,
    resume: bool = False,
    judge: Judge | None = None,
    verifier: Judge | None = None,
    on_progress: Callable[[dict], None] | None = None,
    control: JobControl | None = None,
) -> dict:
    pack = active_pack(settings)
    worker = judge or make_worker(settings)
    if verifier is not None:
        orchestrator = verifier
    elif judge is not None:
        orchestrator = None
    elif settings.judge.verify != "never":
        orchestrator = make_judge(settings)
    else:
        orchestrator = None
    if control is not None:
        worker.control = control
        if orchestrator is not None:
            orchestrator.control = control
    targets = artifacts_needing_audit(
        settings,
        force=force,
        only_ids=set(artifact_ids) if artifact_ids is not None else None,
        resume=resume,
    )
    scoped = artifacts_present(settings)
    catalog_rows = []
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        for row in conn.execute(
            "SELECT id, kind, path, name, content_hash FROM artifacts"
        ).fetchall():
            catalog_rows.append(catalog_row(dict(row)))
    results = []
    errors = []
    findings = 0
    verified = 0
    started = time.monotonic()
    last_result: dict | None = None
    kind_totals = _kind_counts(scoped)
    already = max(len(scoped) - len(targets), 0)

    def emit(**extra) -> dict:
        session_done = len(results) + len(errors)
        done = already + session_done
        elapsed = time.monotonic() - started
        remaining = max(len(targets) - session_done, 0)
        rate = session_done / elapsed if session_done and elapsed > 0 else 0
        halt = control.requested() if control else None
        snapshot = {
            "phase": extra.get("phase", "scoring"),
            "pack_id": pack["pack_id"],
            "total": len(scoped),
            "done": done,
            "remaining": remaining,
            "session_done": session_done,
            "already": already,
            "rate": round(rate, 4) if rate else 0,
            "kind_totals": kind_totals,
            "remaining_kinds": _kind_counts(targets[session_done:]),
            "audited": len(results),
            "error_count": len(errors),
            "finding_count": findings,
            "verified": verified,
            "worker_model": worker.model,
            "orchestrator_model": settings.judge.model,
            "enabled_models": settings.enabled_models(),
            "elapsed_s": round(elapsed),
            "eta_s": round(remaining / rate) if rate else None,
            **{k: v for k, v in extra.items() if k != "phase"},
        }
        if halt:
            snapshot["halt_requested"] = halt
        if last_result is not None:
            snapshot.setdefault("last", last_result)
        if on_progress:
            on_progress(snapshot)
        return snapshot

    emit(phase="start")
    log.info(
        "audit start  %s remaining of %s  pack %s  worker %s  verify %s/%s",
        len(targets),
        len(scoped),
        pack["pack_id"],
        worker.model,
        settings.judge.verify,
        settings.judge.model,
    )
    for artifact in targets:
        halt = control.requested() if control else None
        if halt in {"pause", "stop"}:
            log.info("audit %s after %s", halt, len(results))
            return {
                **emit(phase="paused", halted=halt),
                "skipped": 0,
                "errors": errors,
                "results": results,
            }
        catalog = sibling_catalog(catalog_rows, artifact=artifact)
        model_ids = settings.enabled_models()
        det = deterministic_findings(
            artifact, artifact["text"], catalog_rows, model_ids=model_ids
        )
        emit(
            phase="scoring",
            current=artifact["name"],
            current_kind=artifact.get("kind"),
        )
        log.info(
            "audit %s/%s scoring %s (%s)",
            already + len(results) + len(errors) + 1,
            len(scoped),
            artifact["name"],
            worker.model,
        )
        try:
            payload = audit_artifact(
                worker,
                artifact=artifact,
                text=artifact["text"],
                pack=pack,
                catalog=catalog,
                deterministic=det,
                model_ids=model_ids,
            )
            payload["findings"] = merge_findings(det, payload.get("findings") or [])
            used = worker.model
            if orchestrator is not None and needs_verify(
                payload, det, mode=settings.judge.verify
            ):
                payload = verify_audit(
                    orchestrator,
                    artifact=artifact,
                    text=artifact["text"],
                    worker_payload=payload,
                    model_ids=model_ids,
                )
                payload["findings"] = merge_findings(det, payload.get("findings") or [])
                used = f"{worker.model}+{orchestrator.model}"
                verified += 1
            persisted = persist_audit(
                settings.db_path(),
                artifact=artifact,
                pack_id=pack["pack_id"],
                judge_model=used,
                payload=payload,
                file_text=artifact["text"],
            )
            n = persisted.get("finding_count") or 0
            findings += n
            last_result = {
                "artifact_id": artifact["id"],
                "name": artifact["name"],
                "kind": artifact.get("kind"),
                "finding_count": n,
                "scores": persisted.get("scores") or {},
                "judge_model": used,
            }
            results.append({"artifact": artifact["name"], **persisted})
        except JudgeStopped:
            log.info("audit stopped during %s", artifact["name"])
            return {
                **emit(phase="paused", halted="stop"),
                "skipped": 0,
                "errors": errors,
                "results": results,
            }
        except (JudgeError, Exception) as exc:  # noqa: BLE001 - keep going through the corpus
            errors.append({"artifact": artifact["name"], "error": str(exc)})
            last_result = {
                "artifact_id": artifact.get("id"),
                "name": artifact["name"],
                "kind": artifact.get("kind"),
                "error": str(exc),
            }
            log.warning("audit failed %s: %s", artifact["name"], exc)
        emit(phase="scored", last=last_result)
        if control and control.requested() == "pause":
            log.info("audit paused after %s", artifact["name"])
            return {
                **emit(phase="paused", halted="pause"),
                "skipped": 0,
                "errors": errors,
                "results": results,
            }
    summary = emit(phase="done")
    log.info(
        "audit done  scored %s  verified %s  errors %s  findings %s",
        len(results),
        verified,
        len(errors),
        findings,
    )
    return {
        **summary,
        "skipped": 0,
        "errors": errors,
        "results": results,
    }


def inbox(settings: Settings, *, kind: str | None = None, include_applied: bool = False) -> list[dict]:
    db_path = ensure_db(settings)
    clauses = ["f.status IN ('pending', 'snoozed', 'applied')"]
    args: list = []
    if kind:
        clauses.append("a.kind = ?")
        args.append(kind)
    where = " AND ".join(clauses)
    having = "pending_count > 0" if not include_applied else "pending_count > 0 OR applied_count > 0"
    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT a.id as artifact_id, a.kind, a.name, a.path,
                   SUM(CASE WHEN f.status IN ('pending', 'snoozed') THEN 1 ELSE 0 END) as pending_count,
                   SUM(CASE WHEN f.status = 'applied' THEN 1 ELSE 0 END) as applied_count,
                   SUM(CASE WHEN f.status IN ('pending', 'snoozed') AND f.severity = 'high' THEN 1 ELSE 0 END) as high_count
            FROM findings f
            JOIN artifacts a ON a.id = f.artifact_id
            WHERE {where}
            GROUP BY a.id
            HAVING {having}
            ORDER BY pending_count > 0 DESC, high_count DESC, pending_count DESC, a.name
            """,
            args,
        ).fetchall()
        latest = {
            r["artifact_id"]: r
            for r in conn.execute(
                """
                SELECT a.id as artifact_id, au.scores_json
                FROM artifacts a
                JOIN audits au ON au.artifact_id = a.id
                WHERE au.created_at = (
                    SELECT MAX(created_at) FROM audits WHERE artifact_id = a.id
                )
                """
            ).fetchall()
        }
    items = []
    for row in rows:
        item = dict(row)
        if not artifact_in_scope(item["path"], settings):
            continue
        scores_row = latest.get(row["artifact_id"])
        item["scores"] = json.loads(scores_row["scores_json"]) if scores_row else {}
        item["place"] = place_label(item["path"])
        items.append(item)
    return items


def artifact_in_scope(path: str, settings: Settings) -> bool:
    scopes = settings.scope_paths()
    if not scopes:
        return True
    return in_scope(path, scopes)


def settings_view(settings: Settings) -> dict:
    spots = resolved_spots(settings.scan)
    return {
        **models_view(enabled=settings.enabled_models()),
        "scope": list(settings.scan.scope),
        "scan_paths": [str(p) for p in scan_paths(settings)],
        "spots": [{"path": s.path, "kinds": list(s.kinds)} for s in spots],
        "roots": {
            "skills": list(settings.scan.skills),
            "prompts": list(settings.scan.prompts),
            "memories": list(settings.scan.memories),
            "projects": list(settings.scan.projects),
        },
        "bench": bench_config_view(settings),
        "compare": compare_config_view(settings),
    }


def artifact_detail(settings: Settings, artifact_id: str) -> dict:
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        art = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if not art:
            raise KeyError(artifact_id)
        findings = conn.execute(
            """
            SELECT * FROM findings
            WHERE artifact_id = ? AND status IN ('pending', 'snoozed', 'applied', 'skipped', 'stale')
            ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'snoozed' THEN 1 ELSE 2 END,
                     CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END
            """,
            (artifact_id,),
        ).fetchall()
        audit = conn.execute(
            "SELECT * FROM audits WHERE artifact_id = ? ORDER BY created_at DESC LIMIT 1",
            (artifact_id,),
        ).fetchone()
    path = Path(art["path"])
    text = path.read_text(errors="replace") if path.exists() else ""
    finding_list = []
    for row in findings:
        item = row_to_dict(row)
        item["diff"] = line_diff(item["old_text"], item["new_text"])
        finding_list.append(item)
    return {
        "artifact": row_to_dict(art),
        "content": text,
        "scores": json.loads(audit["scores_json"]) if audit else {},
        "judge_model": audit["judge_model"] if audit else None,
        "findings": finding_list,
    }


def stats(settings: Settings) -> dict:
    db_path = ensure_db(settings)
    pack = None
    with connect(db_path) as conn:
        rows = conn.execute("SELECT id, kind, path FROM artifacts").fetchall()
        scoped = [row for row in rows if artifact_in_scope(row["path"], settings)]
        counts: dict[str, int] = {}
        ids = [row["id"] for row in scoped]
        for row in scoped:
            kind = row["kind"]
            counts[kind] = counts.get(kind, 0) + 1
        if ids:
            placeholders = ",".join("?" * len(ids))
            pending = conn.execute(
                f"SELECT COUNT(*) AS n FROM findings WHERE status = 'pending' AND artifact_id IN ({placeholders})",
                ids,
            ).fetchone()["n"]
            applied = conn.execute(
                f"SELECT COUNT(*) AS n FROM findings WHERE status = 'applied' AND artifact_id IN ({placeholders})",
                ids,
            ).fetchone()["n"]
            reviewable = conn.execute(
                f"SELECT COUNT(*) AS n FROM findings WHERE status IN ('pending', 'snoozed') AND artifact_id IN ({placeholders})",
                ids,
            ).fetchone()["n"]
        else:
            pending = 0
            applied = 0
            reviewable = 0
        pack_row = conn.execute(
            "SELECT id, fetched_at, sources_json FROM rule_packs WHERE is_active = 1"
        ).fetchone()
        if pack_row:
            pack = {
                "id": pack_row["id"],
                "fetched_at": pack_row["fetched_at"],
                "sources": json.loads(pack_row["sources_json"]),
            }
    return {
        "artifacts": counts,
        "pending": pending,
        "reviewable": reviewable,
        "applied": applied,
        "pack": pack,
        "scope": list(settings.scan.scope),
        "scan_paths": [str(p) for p in scan_paths(settings)],
        "spots": [{"path": s.path, "kinds": list(s.kinds)} for s in resolved_spots(settings.scan)],
        "roots": {
            "skills": list(settings.scan.skills),
            "prompts": list(settings.scan.prompts),
            "memories": list(settings.scan.memories),
            "projects": list(settings.scan.projects),
        },
        "models": models_view(enabled=settings.enabled_models()),
        "judge": {
            "backend": settings.judge.backend,
            "worker": settings.judge.worker_model,
            "orchestrator": settings.judge.model,
            "effort": settings.judge.effort,
            "verify": settings.judge.verify,
        },
    }


def apply(settings: Settings, finding_id: str, *, new_text: str | None = None) -> dict:
    return apply_finding(
        settings.db_path(),
        finding_id,
        backup_dir=settings.data_path() / "backups",
        edited_new_text=new_text,
    )


def apply_many(settings: Settings, finding_ids: list[str]) -> dict:
    return apply_findings(
        settings.db_path(),
        finding_ids,
        backup_dir=settings.data_path() / "backups",
    )


def pending_finding_ids(settings: Settings, artifact_id: str) -> list[str]:
    with connect(settings.db_path()) as conn:
        rows = conn.execute(
            """
            SELECT id FROM findings
            WHERE artifact_id = ? AND status IN ('pending', 'snoozed')
            ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END
            """,
            (artifact_id,),
        ).fetchall()
    return [row["id"] for row in rows]


def stack_key(item: dict) -> str:
    return item.get("name") or item.get("path") or ""


def pending_finding_ids_for_stack(
    settings: Settings, name: str, *, kind: str | None = None
) -> list[str]:
    ids: list[str] = []
    for item in inbox(settings, kind=kind or None):
        if stack_key(item) != name:
            continue
        ids.extend(pending_finding_ids(settings, item["artifact_id"]))
    return ids


def pending_finding_ids_all(settings: Settings) -> list[str]:
    ids: list[str] = []
    for item in inbox(settings, kind=None):
        ids.extend(pending_finding_ids(settings, item["artifact_id"]))
    return ids


def skip(settings: Settings, finding_id: str, status: str = "skipped") -> None:
    skip_finding(settings.db_path(), finding_id, status=status)


def undo(settings: Settings, finding_id: str) -> dict:
    return undo_finding(settings.db_path(), finding_id)


def start_job(settings: Settings, kind: str) -> str:
    db_path = ensure_db(settings)
    if kind in CLAUDE_JOBS:
        with connect(db_path) as conn:
            row = conn.execute(
                "SELECT id, kind FROM jobs WHERE kind IN ('audit', 'bench', 'topics', 'compare') AND status = 'running' LIMIT 1"
            ).fetchone()
        if row:
            raise JobBusy(f"a {row['kind']} is already running")
    job_id = str(uuid.uuid4())
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, kind, status, created_at, detail) VALUES (?, ?, 'running', ?, '{}')",
            (job_id, kind, iso_now()),
        )
    return job_id


def update_job(settings: Settings, job_id: str, detail: dict) -> None:
    with connect(settings.db_path()) as conn:
        conn.execute(
            "UPDATE jobs SET detail = ? WHERE id = ? AND status = 'running'",
            (json.dumps(detail), job_id),
        )


def finish_job(settings: Settings, job_id: str, *, status: str, detail: dict) -> None:
    stored = {k: v for k, v in detail.items() if k != "results"}
    with connect(settings.db_path()) as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, finished_at = ?, detail = ? WHERE id = ?",
            (status, iso_now(), json.dumps(stored), job_id),
        )


def request_halt(settings: Settings, job_id: str, action: str) -> dict:
    if action not in {"pause", "stop"}:
        raise ValueError(action)
    job = get_job(settings, job_id)
    if not job:
        raise KeyError(job_id)
    if job["status"] != "running":
        raise JobBusy(f"job is {job['status']}")
    control = get_control(job_id)
    if control:
        control.request(action)
    detail = dict(job["detail"] or {})
    detail["halt_requested"] = action
    update_job(settings, job_id, detail)
    return get_job(settings, job_id) or job


def fail_stale_jobs(settings: Settings, reason: str) -> int:
    db_path = ensure_db(settings)
    n = 0
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM jobs WHERE status = 'running'").fetchall()
        now = iso_now()
        for row in rows:
            detail = json.loads(row["detail"] or "{}")
            detail["halted"] = "restart"
            detail["halt_reason"] = reason
            conn.execute(
                "UPDATE jobs SET status = 'paused', finished_at = ?, detail = ? WHERE id = ?",
                (now, json.dumps(detail), row["id"]),
            )
            n += 1
        conn.execute("UPDATE bench_runs SET status = 'paused' WHERE status = 'running'")
        conn.execute("UPDATE compare_runs SET status = 'paused' WHERE status = 'running'")
    return n


def _job_from_row(row) -> dict:
    data = dict(row)
    data["detail"] = json.loads(data["detail"] or "{}")
    return data


def get_job(settings: Settings, job_id: str) -> dict | None:
    with connect(settings.db_path()) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return None
    return _job_from_row(row)


def list_jobs(settings: Settings, *, status: str | None = None) -> list[dict]:
    db_path = ensure_db(settings)
    with connect(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT 20",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT 20"
            ).fetchall()
    return [_job_from_row(row) for row in rows]


def bench_config_view(settings: Settings) -> dict:
    from prompt_doctor.bench import DEFAULT_TOPICS
    from prompt_doctor.config import BenchConfig

    cfg = settings.bench or BenchConfig()
    topics = [t.model_dump() for t in cfg.topics] or list(DEFAULT_TOPICS)
    cwd = expand(cfg.cwd)
    return {
        "cwd": str(cwd) if cwd.is_dir() else cfg.cwd,
        "model": cfg.model,
        "effort": cfg.effort,
        "repeats": cfg.repeats,
        "timeout_s": cfg.timeout_s,
        "topics": topics,
    }


def bench_state(settings: Settings) -> dict:
    ensure_db(settings)
    data = bench_config_view(settings)
    data.update(comparison(settings.db_path()))
    data["open"] = latest_open_run(settings.db_path())
    return data


def save_bench(settings: Settings, **fields) -> dict:
    from prompt_doctor.config import BenchConfig

    dumped = write_bench(config_path=settings.config_file_path(), **fields)
    settings.bench = BenchConfig.model_validate(dumped)
    return bench_state(settings)


def run_bench_job(
    settings: Settings,
    arm: str,
    *,
    resume: bool = False,
    job_id: str | None = None,
    on_progress=None,
    control=None,
) -> dict:
    ensure_db(settings)
    cfg = bench_config_view(settings)
    resume_id = None
    if resume:
        open_run = latest_open_run(settings.db_path())
        if not open_run:
            raise ValueError("no paused bench to resume")
        resume_id = open_run["id"]
        arm = open_run["arm"]
    return execute_bench(
        db_path=settings.db_path(),
        arm=arm,
        cwd=cfg["cwd"],
        model=cfg["model"],
        effort=cfg["effort"],
        repeats=cfg["repeats"],
        topics=cfg["topics"],
        cli=settings.judge.cli,
        timeout_s=cfg["timeout_s"],
        job_id=job_id,
        resume_run_id=resume_id,
        control=control,
        on_progress=on_progress,
    )


def compare_config_view(settings: Settings) -> dict:
    from prompt_doctor.bench import DEFAULT_TOPICS
    from prompt_doctor.compare import catalog_view
    from prompt_doctor.config import CompareConfig

    cfg = settings.compare or CompareConfig()
    topics = [t.model_dump() for t in cfg.topics] or list(DEFAULT_TOPICS)
    cwd = expand(cfg.cwd)
    return {
        "cwd": str(cwd) if cwd.is_dir() else cfg.cwd,
        "model": cfg.model,
        "effort": cfg.effort,
        "repeats": cfg.repeats,
        "timeout_s": cfg.timeout_s,
        "topics": topics,
        "catalog": catalog_view(),
    }


def compare_state(
    settings: Settings,
    *,
    before_id: str | None = None,
    after_id: str | None = None,
) -> dict:
    from prompt_doctor.compare import list_runs

    ensure_db(settings)
    data = compare_config_view(settings)
    data.update(
        compare_pair(
            settings.db_path(),
            before_id=before_id,
            after_id=after_id,
            model=data["model"],
            cwd=data["cwd"],
        )
    )
    data["open"] = latest_open_compare(settings.db_path())
    data["runs"] = list_runs(settings.db_path())
    return data


def save_compare(settings: Settings, **fields) -> dict:
    from prompt_doctor.config import CompareConfig

    dumped = write_compare(config_path=settings.config_file_path(), **fields)
    settings.compare = CompareConfig.model_validate(dumped)
    return compare_state(settings)


def run_compare_job(
    settings: Settings,
    arm: str,
    *,
    description: str = "",
    resume: bool = False,
    baseline_id: str | None = None,
    model: str | None = None,
    job_id: str | None = None,
    on_progress=None,
    control=None,
    invoke=None,
) -> dict:
    ensure_db(settings)
    if model:
        save_compare(settings, model=model)
    cfg = compare_config_view(settings)
    resume_id = None
    if resume:
        open_run = latest_open_compare(settings.db_path())
        if not open_run:
            raise ValueError("no paused compare to resume")
        resume_id = open_run["id"]
        arm = open_run["arm"]
        description = open_run.get("description") or description
        baseline_id = open_run.get("baseline_id")
    return execute_compare(
        db_path=settings.db_path(),
        arm=arm,
        cwd=cfg["cwd"],
        model=cfg["model"],
        effort=cfg["effort"],
        repeats=cfg["repeats"],
        topics=cfg["topics"],
        description=description,
        baseline_id=baseline_id,
        cli=settings.judge.cli,
        timeout_s=cfg["timeout_s"],
        job_id=job_id,
        resume_run_id=resume_id,
        control=control,
        on_progress=on_progress,
        invoke=invoke,
    )


def run_topics_job(
    settings: Settings,
    *,
    invoke=None,
    on_progress=None,
    control=None,
    target: str = "bench",
) -> dict:
    from prompt_doctor.topics import generate_topics

    if target not in {"bench", "compare"}:
        raise ValueError("target must be bench or compare")
    ensure_db(settings)
    runner = invoke
    if runner is None:
        judge = make_worker(settings)
        judge.control = control
        runner = judge.complete_tool
    project_cwd = None
    if target == "compare":
        project_cwd = compare_config_view(settings)["cwd"]
    result = generate_topics(
        settings, invoke=runner, on_progress=on_progress, project_cwd=project_cwd
    )
    result["target"] = target
    if not result.get("used_defaults"):
        if target == "compare":
            save_compare(settings, topics=result["topics"])
            result["topics"] = compare_config_view(settings)["topics"]
        else:
            save_bench(settings, topics=result["topics"])
            result["topics"] = bench_config_view(settings)["topics"]
    return result
