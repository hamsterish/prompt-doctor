from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from prompt_doctor import service
from prompt_doctor.apply import ApplyError
from prompt_doctor.browse import list_dir, native_pick_folder
from prompt_doctor.config import (
    Settings,
    apply_spots_to_settings,
    persist_enabled_models,
    persist_scan_scope,
    persist_scan_spots,
)
from prompt_doctor.service import JobBusy

WEB_DIR = Path(__file__).parent / "web"


class EditBody(BaseModel):
    new_text: str | None = None


class BulkApplyBody(BaseModel):
    finding_ids: list[str] | None = None


class StackApplyBody(BaseModel):
    name: str
    kind: str | None = None


class SkipBody(BaseModel):
    status: str = "skipped"


class ModelsBody(BaseModel):
    enabled: list[str]


class ScopeBody(BaseModel):
    paths: list[str]


class SpotsBody(BaseModel):
    spots: list[dict]


class AuditBody(BaseModel):
    force: bool = False
    resume: bool = False
    artifact_ids: list[str] | None = None


class BenchBody(BaseModel):
    arm: str = "baseline"
    resume: bool = False


class BenchSettingsBody(BaseModel):
    cwd: str | None = None
    model: str | None = None
    effort: str | None = None
    repeats: int | None = None
    topics: list[dict] | None = None


class CompareBody(BaseModel):
    arm: str = "baseline"
    resume: bool = False
    note: str | None = None
    baseline_id: str | None = None
    model: str | None = None


class CompareSettingsBody(BaseModel):
    cwd: str | None = None
    model: str | None = None
    effort: str | None = None
    repeats: int | None = None
    topics: list[dict] | None = None


class TopicsBody(BaseModel):
    target: str = "bench"


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        from prompt_doctor.config import load_settings, write_default_config

        write_default_config()
        settings = load_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger = logging.getLogger("prompt_doctor")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
            logger.addHandler(handler)
            logger.propagate = False
        service.fail_stale_jobs(settings, "server restarted while a job was running")
        yield

    app = FastAPI(title="Prompt Doctor", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/stats")
    def stats():
        return service.stats(settings)

    @app.get("/api/settings")
    def get_settings():
        return service.settings_view(settings)

    @app.put("/api/settings/models")
    def put_models(body: ModelsBody):
        try:
            ids = persist_enabled_models(
                body.enabled, config_path=settings.config_file_path()
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        settings.models.enabled = ids
        return service.settings_view(settings)

    @app.put("/api/settings/scope")
    def put_scope(body: ScopeBody):
        try:
            value = persist_scan_scope(
                body.paths, config_path=settings.config_file_path()
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        settings.scan.scope = value
        return service.settings_view(settings)

    @app.put("/api/settings/spots")
    def put_spots(body: SpotsBody):
        try:
            value = persist_scan_spots(
                body.spots, config_path=settings.config_file_path()
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        apply_spots_to_settings(settings, value)
        return service.settings_view(settings)

    @app.get("/api/browse")
    def browse(path: str | None = None):
        try:
            return list_dir(path)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/browse/native")
    def browse_native():
        chosen = native_pick_folder()
        if not chosen:
            raise HTTPException(409, "folder picker cancelled")
        return {"path": chosen}

    @app.get("/api/inbox")
    def inbox(kind: str | None = None, include_applied: bool = False):
        return {"items": service.inbox(settings, kind=kind, include_applied=include_applied)}

    @app.get("/api/artifacts/{artifact_id}")
    def artifact(artifact_id: str):
        try:
            return service.artifact_detail(settings, artifact_id)
        except KeyError:
            raise HTTPException(404, "artifact not found") from None

    @app.post("/api/findings/{finding_id}/apply")
    def apply(finding_id: str, body: EditBody | None = None):
        try:
            return service.apply(
                settings, finding_id, new_text=body.new_text if body else None
            )
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/findings/{finding_id}/skip")
    def skip(finding_id: str, body: SkipBody | None = None):
        status = body.status if body else "skipped"
        try:
            service.skip(settings, finding_id, status=status)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "status": status}

    @app.post("/api/findings/{finding_id}/undo")
    def undo(finding_id: str):
        try:
            return service.undo(settings, finding_id)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/artifacts/{artifact_id}/apply")
    def bulk_apply(artifact_id: str, body: BulkApplyBody | None = None):
        ids = (body.finding_ids if body and body.finding_ids else None) or service.pending_finding_ids(
            settings, artifact_id
        )
        if not ids:
            return {"applied": [], "failed": [], "stale_ids": []}
        try:
            return service.apply_many(settings, ids)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/stacks/apply")
    def stack_apply(body: StackApplyBody):
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(400, "stack name required")
        ids = service.pending_finding_ids_for_stack(
            settings, name, kind=body.kind or None
        )
        if not ids:
            return {"applied": [], "failed": [], "stale_ids": []}
        try:
            return service.apply_many(settings, ids)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/inbox/apply")
    def inbox_apply():
        ids = service.pending_finding_ids_all(settings)
        if not ids:
            return {"applied": [], "failed": [], "stale_ids": []}
        try:
            return service.apply_many(settings, ids)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _run(kind: str, fn: Callable[[Callable[[dict], None], service.JobControl | None], dict]):
        try:
            job_id = service.start_job(settings, kind)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        control = service.register_control(job_id) if kind in service.CLAUDE_JOBS else None

        def worker():
            def progress(detail: dict) -> None:
                service.update_job(settings, job_id, detail)

            try:
                detail = fn(progress, control)
                status = "paused" if detail.get("phase") == "paused" else "ok"
                service.finish_job(settings, job_id, status=status, detail=detail)
            except Exception as exc:  # noqa: BLE001 - jobs must not kill the UI process
                service.finish_job(
                    settings, job_id, status="error", detail={"error": str(exc)}
                )
            finally:
                service.unregister_control(job_id)

        threading.Thread(target=worker, daemon=True).start()
        return {"job_id": job_id}

    @app.post("/api/jobs/scan")
    def job_scan():
        return _run("scan", lambda progress, _control: service.upsert_scan(settings))

    @app.post("/api/jobs/ingest")
    def job_ingest():
        return _run(
            "ingest",
            lambda _progress, _control: service.run_ingest(settings, use_network=True),
        )

    @app.post("/api/jobs/audit")
    def job_audit(body: AuditBody | None = None, force: bool = False):
        force = force or bool(body and body.force)
        resume = bool(body and body.resume)
        artifact_ids = body.artifact_ids if body else None
        if artifact_ids is not None and not artifact_ids:
            raise HTTPException(400, "artifact_ids must not be empty")
        return _run(
            "audit",
            lambda progress, control: service.run_audit(
                settings,
                force=force,
                resume=resume,
                artifact_ids=artifact_ids,
                on_progress=progress,
                control=control,
            ),
        )

    @app.post("/api/jobs/topics")
    def job_topics(body: TopicsBody | None = None):
        target = (body.target if body else "bench") or "bench"
        if target not in {"bench", "compare"}:
            raise HTTPException(400, "target must be bench or compare")
        return _run(
            "topics",
            lambda progress, control: service.run_topics_job(
                settings, on_progress=progress, control=control, target=target
            ),
        )

    @app.get("/api/bench")
    def bench_get():
        return service.bench_state(settings)

    @app.put("/api/bench")
    def bench_put(body: BenchSettingsBody):
        try:
            return service.save_bench(
                settings,
                cwd=body.cwd,
                model=body.model,
                effort=body.effort,
                repeats=body.repeats,
                topics=body.topics,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/jobs/bench")
    def job_bench(body: BenchBody | None = None):
        arm = (body.arm if body else "baseline") or "baseline"
        resume = bool(body and body.resume)
        if not resume and arm not in ("baseline", "after"):
            raise HTTPException(400, "arm must be baseline or after")
        if resume:
            service.ensure_db(settings)
            from prompt_doctor.bench import latest_open_run

            if not latest_open_run(settings.db_path()):
                raise HTTPException(400, "no paused bench to resume")
        try:
            job_id = service.start_job(settings, "bench")
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        control = service.register_control(job_id)

        def worker():
            def progress(detail: dict) -> None:
                service.update_job(settings, job_id, detail)

            try:
                detail = service.run_bench_job(
                    settings,
                    arm,
                    resume=resume,
                    job_id=job_id,
                    on_progress=progress,
                    control=control,
                )
                status = "paused" if detail.get("phase") == "paused" else "ok"
                service.finish_job(settings, job_id, status=status, detail=detail)
            except Exception as exc:  # noqa: BLE001
                service.finish_job(
                    settings, job_id, status="error", detail={"error": str(exc)}
                )
            finally:
                service.unregister_control(job_id)

        threading.Thread(target=worker, daemon=True).start()
        return {"job_id": job_id}

    @app.get("/api/compare")
    def compare_get(before: str | None = None, after: str | None = None):
        return service.compare_state(settings, before_id=before, after_id=after)

    @app.put("/api/compare")
    def compare_put(body: CompareSettingsBody):
        try:
            return service.save_compare(
                settings,
                cwd=body.cwd,
                model=body.model,
                effort=body.effort,
                repeats=body.repeats,
                topics=body.topics,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/jobs/compare")
    def job_compare(body: CompareBody | None = None):
        arm = (body.arm if body else "baseline") or "baseline"
        resume = bool(body and body.resume)
        note = (body.note if body else None) or ""
        baseline_id = body.baseline_id if body else None
        model = body.model if body else None
        if not resume and arm not in ("baseline", "after"):
            raise HTTPException(400, "arm must be baseline or after")
        if resume:
            service.ensure_db(settings)
            from prompt_doctor.compare import latest_open_run as latest_open_compare

            if not latest_open_compare(settings.db_path()):
                raise HTTPException(400, "no paused compare to resume")
        try:
            job_id = service.start_job(settings, "compare")
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        control = service.register_control(job_id)

        def worker():
            def progress(detail: dict) -> None:
                service.update_job(settings, job_id, detail)

            try:
                detail = service.run_compare_job(
                    settings,
                    arm,
                    description=note,
                    resume=resume,
                    baseline_id=baseline_id,
                    model=model,
                    job_id=job_id,
                    on_progress=progress,
                    control=control,
                )
                status = "paused" if detail.get("phase") == "paused" else "ok"
                service.finish_job(settings, job_id, status=status, detail=detail)
            except Exception as exc:  # noqa: BLE001
                service.finish_job(
                    settings, job_id, status="error", detail={"error": str(exc)}
                )
            finally:
                service.unregister_control(job_id)

        threading.Thread(target=worker, daemon=True).start()
        return {"job_id": job_id}

    @app.post("/api/jobs/{job_id}/pause")
    def job_pause(job_id: str):
        try:
            return service.request_halt(settings, job_id, "pause")
        except KeyError:
            raise HTTPException(404, "job not found") from None
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/stop")
    def job_stop(job_id: str):
        try:
            return service.request_halt(settings, job_id, "stop")
        except KeyError:
            raise HTTPException(404, "job not found") from None
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/jobs")
    def jobs(status: str | None = None):
        return {"items": service.list_jobs(settings, status=status)}

    @app.get("/api/jobs/{job_id}")
    def job_get(job_id: str):
        job = service.get_job(settings, job_id)
        if not job:
            raise HTTPException(404, "job not found")
        return job

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
