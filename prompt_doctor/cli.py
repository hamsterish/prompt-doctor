from __future__ import annotations

import json
import os
import time
from pathlib import Path

import typer
import uvicorn

from prompt_doctor.config import (
    Settings,
    apply_spots_to_settings,
    default_scan_spots,
    load_settings,
    match_spot,
    parse_kinds_arg,
    persist_scan_scope,
    persist_scan_spots,
    resolved_spots,
    write_default_config,
)

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Audit local skills, prompts, and memories.")
spots_app = typer.Typer(
    help="Folders to scan, and which artefact kinds each one contributes.",
    no_args_is_help=False,
)
scope_app = typer.Typer(
    help="Temporarily limit a scan to one or more folders.",
    no_args_is_help=False,
)
app.add_typer(spots_app, name="spots")
app.add_typer(scope_app, name="scope")


def _settings() -> Settings:
    raw = os.environ.get("PROMPT_DOCTOR_CONFIG")
    if raw:
        return load_settings(Path(raw).expanduser())
    write_default_config()
    return load_settings()


def _fail(exc: Exception) -> None:
    typer.echo(str(exc), err=True)
    raise typer.Exit(1) from exc


def _spot_dicts(settings: Settings) -> list[dict]:
    return [{"path": s.path, "kinds": list(s.kinds)} for s in resolved_spots(settings.scan)]


def _echo_spots(settings: Settings) -> None:
    spots = resolved_spots(settings.scan)
    if not spots:
        typer.echo("no scan spots")
        return
    for spot in spots:
        kinds = ",".join(spot.kinds) if spot.kinds else "off"
        typer.echo(f"{spot.path}  {kinds}")


def _save_spots(settings: Settings, spots: list[dict], *, must_exist: bool = True) -> None:
    try:
        saved = persist_scan_spots(
            spots, config_path=settings.config_file_path(), must_exist=must_exist
        )
    except ValueError as exc:
        _fail(exc)
    apply_spots_to_settings(settings, saved)
    _echo_spots(settings)


def _echo_scope(settings: Settings) -> None:
    paths = list(settings.scan.scope)
    if not paths:
        typer.echo("no limit  (all scan spots)")
        return
    for path in paths:
        typer.echo(path)


@app.command()
def scan() -> None:
    """Discover skills, prompts, memories, and lessons on this machine."""
    from prompt_doctor import service

    result = service.upsert_scan(_settings())
    typer.echo(f"scanned {result['count']} artifacts  {result['kinds']}")


@app.command()
def ingest(
    offline: bool = typer.Option(False, help="Use the shipped seed pack, skip the network."),
) -> None:
    """Refresh vendor best-practice pages and compile a rule pack."""
    from prompt_doctor import service

    result = service.run_ingest(_settings(), use_network=not offline)
    typer.echo(
        f"pack {result['pack_id']}  {result['rule_count']} rules  sources={result['sources']}"
    )


@app.command()
def audit(
    force: bool = typer.Option(
        False,
        help="Re-audit files already scored for this pack, even if pending or skipped findings remain.",
    ),
) -> None:
    """Score artifacts against the active rule pack."""
    from prompt_doctor import service

    result = service.run_audit(
        _settings(),
        force=force,
        on_progress=lambda p: (
            typer.echo(
                f"{p['done']}/{p['total']}  scoring {p['current']}"
                + (f"  ~{p['eta_s']}s left" if p.get("eta_s") is not None else ""),
                err=True,
            )
            if p.get("current")
            else None
        ),
    )
    typer.echo(
        f"audited {result['audited']}  pack {result['pack_id']}  errors {len(result['errors'])}"
    )
    for err in result["errors"]:
        typer.echo(f"  {err['artifact']}: {err['error']}", err=True)


_CHANGED_FILE_OPTION = typer.Option(
    (),
    "--changed-file",
    help="Explicit changed file (repeatable). Overrides --base-ref/--head-ref.",
)
_TARGET_MODEL_OPTION = typer.Option(
    (),
    "--target-model",
    help="Catalog id (sonnet-5) or platform model id (claude-sonnet-4-5), repeatable. "
    "Default: models.enabled from config, for this run only.",
)
_INCLUDE_KIND_OPTION = typer.Option(
    (),
    "--include-kind",
    help="Restrict to these kinds (skill, prompt, memory, lesson, graph), repeatable. "
    "Default: every kind classify() recognises.",
)


@app.command()
def ci(
    base_ref: str | None = typer.Option(
        None, "--base-ref", help="Diff against this ref (e.g. origin/main). Needs --changed-file otherwise."
    ),
    head_ref: str | None = typer.Option(
        None, "--head-ref", help="Diff up to this ref. Default HEAD. Only used with --base-ref."
    ),
    changed_file: list[str] = _CHANGED_FILE_OPTION,
    target_model: list[str] = _TARGET_MODEL_OPTION,
    include_kind: list[str] = _INCLUDE_KIND_OPTION,
    deterministic_only: bool = typer.Option(
        False, "--deterministic-only", help="Skip all LLM calls; run only the deterministic checks."
    ),
    jobs: int = typer.Option(4, "--jobs", min=1, help="Worker concurrency."),
    fail_on: str = typer.Option(
        "high", "--fail-on", help="Minimum severity that fails the gate: high, medium, low, never."
    ),
    output_format: str = typer.Option("text", "--format", help="text, json, or github."),
    max_files: int = typer.Option(25, "--max-files", min=1, help="Scan at most this many changed files."),
    timeout_s: float | None = typer.Option(None, "--timeout-s", help="Overall wall-clock budget, in seconds."),
    effort: str | None = typer.Option(None, "--effort", help="Override judge effort for this run."),
) -> None:
    """Read-only CI gate: audit only the changed, prompt-bearing files.

    Never writes to scanned files. Defaults to worker_model as judge with no
    Opus verify pass. In CI, prefer `judge.backend: api` with ANTHROPIC_BASE_URL
    pointing at a LiteLLM / OpenAI-compatible gateway over the claude-cli backend.
    """
    from prompt_doctor import ci as ci_module
    from prompt_doctor import service

    if fail_on not in ci_module.FAIL_ON_LEVELS:
        _fail(ValueError(f"--fail-on must be one of: {', '.join(ci_module.FAIL_ON_LEVELS)}"))
    if output_format not in ci_module.FORMATS:
        _fail(ValueError(f"--format must be one of: {', '.join(ci_module.FORMATS)}"))

    settings = _settings()
    try:
        pack = service.active_pack(settings)
    except Exception as exc:  # noqa: BLE001
        _fail(exc)

    started = time.monotonic()
    remaining_s = None if timeout_s is None else (lambda: timeout_s - (time.monotonic() - started))
    judge_factory = (
        None
        if deterministic_only
        else ci_module.build_judge_factory(settings, effort=effort, remaining_s=remaining_s)
    )
    report = ci_module.run_ci(
        settings,
        pack=pack,
        base_ref=base_ref,
        head_ref=head_ref,
        changed_files=list(changed_file) or None,
        target_models=list(target_model) or None,
        include_kinds=list(include_kind) or None,
        deterministic_only=deterministic_only,
        jobs=jobs,
        fail_on=fail_on,
        max_files=max_files,
        timeout_s=timeout_s,
        judge_factory=judge_factory,
    )

    if output_format == "json":
        typer.echo(json.dumps(report.to_json_dict(), separators=(",", ":")))
    elif output_format == "github":
        for line in ci_module.format_github(report, fail_on=fail_on):
            typer.echo(line)
    else:
        for line in ci_module.format_text(report):
            typer.echo(line)
    for warning in report.warnings:
        typer.echo(f"warning: {warning}", err=True)
    for error in report.errors:
        typer.echo(f"error: {error}", err=True)
    raise typer.Exit(report.exit_code)


@app.command()
def serve(
    port: int | None = typer.Option(None, help="Override the configured port."),
) -> None:
    """Open the review UI (default http://127.0.0.1:8787)."""
    settings = _settings()
    host = settings.bind
    bind_port = port or settings.port
    uvicorn.run(
        "prompt_doctor.server:create_app",
        factory=True,
        host=host,
        port=bind_port,
        log_level="info",
    )


@app.command("install-schedule")
def install_schedule() -> None:
    """Install a weekly Sunday launchd job on macOS (ingest + scan + audit)."""
    from prompt_doctor.schedule import install_launchd

    path = install_launchd(_settings())
    typer.echo(f"installed {path}")


def _echo_progress(detail: dict) -> None:
    current = detail.get("current")
    if not current:
        return
    done = detail.get("done")
    total = detail.get("total")
    if done is not None and total is not None:
        typer.echo(f"{done}/{total}  {current}", err=True)
    else:
        typer.echo(str(current), err=True)


@app.command()
def bench(
    arm: str = typer.Option(
        "baseline",
        help="baseline/before or after. Ignored with --resume.",
    ),
    resume: bool = typer.Option(False, help="Continue a paused measurement."),
    cwd: str | None = typer.Option(
        None,
        help="Project folder Claude Code should load. Default is the configured folder, or .",
    ),
    repeats: int | None = typer.Option(
        None,
        min=1,
        help="Measured runs per question. Warmup is extra and discarded.",
    ),
    show: bool = typer.Option(
        False,
        "--show",
        help="Print the latest before/after table and exit. Still saves --cwd/--repeats if given.",
    ),
) -> None:
    """Measure the same questions before and after you apply, using this machine's Claude login."""
    from prompt_doctor import service
    from prompt_doctor.bench import format_bench_report, resolve_arm

    settings = _settings()
    try:
        if cwd is not None or repeats is not None:
            service.save_bench(settings, cwd=cwd, repeats=repeats)
        if show:
            typer.echo(format_bench_report(service.bench_state(settings)))
            return
        chosen = resolve_arm(arm) if not resume else "baseline"
        job_id = service.start_job(settings, "bench")
    except (ValueError, service.JobBusy) as exc:
        _fail(exc)

    control = service.register_control(job_id)
    try:
        result = service.run_bench_job(
            settings,
            chosen,
            resume=resume,
            job_id=job_id,
            on_progress=_echo_progress,
            control=control,
        )
        status = "paused" if result.get("phase") == "paused" else "ok"
        if result.get("status") == "error":
            status = "error"
        service.finish_job(settings, job_id, status=status, detail=result)
        typer.echo(
            f"{result['arm']}  {result['done']}/{result['total']}  status {result['status']}"
        )
        typer.echo(format_bench_report(service.bench_state(settings)))
    except Exception as exc:  # noqa: BLE001
        service.finish_job(settings, job_id, status="error", detail={"error": str(exc)})
        _fail(exc)
    finally:
        service.unregister_control(job_id)


@app.command("compare")
def compare_cmd(
    arm: str = typer.Option(
        "baseline",
        help="baseline/before or after. Ignored with --resume.",
    ),
    resume: bool = typer.Option(False, help="Continue a paused compare run."),
    cwd: str | None = typer.Option(
        None,
        help="Project folder Claude Code should load. Default is the configured folder, or .",
    ),
    model: str | None = typer.Option(
        None,
        help="One model for this run. Catalog id (sonnet-5) or a CLI/gateway id.",
    ),
    note: str | None = typer.Option(
        None,
        "--note",
        help="What this run is. Required unless --show or --resume.",
    ),
    repeats: int | None = typer.Option(
        None,
        min=1,
        help="Measured runs per question. Warmup is extra and discarded.",
    ),
    before: str | None = typer.Option(
        None,
        help="Run id to show as before. Used with --show.",
    ),
    after: str | None = typer.Option(
        None,
        help="Run id to show as after. Used with --show.",
    ),
    show: bool = typer.Option(
        False,
        "--show",
        help="Print a before/after table and exit. Still saves --cwd/--repeats/--model if given.",
    ),
) -> None:
    """Measure one model in a project folder. Each run has a dated id and a note. Independent of Review."""
    from prompt_doctor import service
    from prompt_doctor.bench import resolve_arm
    from prompt_doctor.compare import format_compare_report

    settings = _settings()
    try:
        fields = {}
        if cwd is not None:
            fields["cwd"] = cwd
        if repeats is not None:
            fields["repeats"] = repeats
        if model is not None:
            fields["model"] = model
        if fields:
            service.save_compare(settings, **fields)
        if show:
            typer.echo(
                format_compare_report(
                    service.compare_state(settings, before_id=before, after_id=after)
                )
            )
            return
        chosen = resolve_arm(arm) if not resume else "baseline"
        job_id = service.start_job(settings, "compare")
    except (ValueError, service.JobBusy) as exc:
        _fail(exc)

    control = service.register_control(job_id)
    try:
        result = service.run_compare_job(
            settings,
            chosen,
            description=note or "",
            resume=resume,
            job_id=job_id,
            on_progress=_echo_progress,
            control=control,
        )
        status = "paused" if result.get("phase") == "paused" else "ok"
        if result.get("status") == "error":
            status = "error"
        service.finish_job(settings, job_id, status=status, detail=result)
        typer.echo(
            f"{result['run_id']}  {result['arm']}  {result['done']}/{result['total']}  status {result['status']}"
        )
        typer.echo(format_compare_report(service.compare_state(settings)))
    except Exception as exc:  # noqa: BLE001
        service.finish_job(settings, job_id, status="error", detail={"error": str(exc)})
        _fail(exc)
    finally:
        service.unregister_control(job_id)


@app.command()
def topics(
    target: str = typer.Option(
        "bench",
        help="Write questions to bench (apply-tied) or compare.",
    ),
) -> None:
    """Draft questions from local CLAUDE.md, skills, and memory."""
    from prompt_doctor import service

    settings = _settings()
    if target not in {"bench", "compare"}:
        _fail(ValueError("target must be bench or compare"))
    try:
        job_id = service.start_job(settings, "topics")
    except service.JobBusy as exc:
        _fail(exc)

    control = service.register_control(job_id)
    try:
        result = service.run_topics_job(
            settings,
            on_progress=_echo_progress,
            control=control,
            target=target,
        )
        service.finish_job(settings, job_id, status="ok", detail=result)
        if result.get("used_defaults"):
            typer.echo(result.get("reason") or "kept starter questions")
            return
        typer.echo(
            f"wrote {len(result['topics'])} questions from {result['source']} ({result['count']} files)"
        )
    except Exception as exc:  # noqa: BLE001
        service.finish_job(settings, job_id, status="error", detail={"error": str(exc)})
        _fail(exc)
    finally:
        service.unregister_control(job_id)


@app.command()
def status() -> None:
    """Print corpus and inbox counts."""
    from prompt_doctor import service

    info = service.stats(_settings())
    typer.echo(info)


@spots_app.callback(invoke_without_command=True)
def spots_root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        _echo_spots(_settings())


@spots_app.command("list")
def spots_list() -> None:
    """Print configured scan folders and their kinds."""
    _echo_spots(_settings())


@spots_app.command("add")
def spots_add(
    path: str = typer.Argument(..., help="Folder or file to scan."),
    kinds: str | None = typer.Option(
        None,
        "--kinds",
        help="Comma-separated: skill,prompt,memory,lesson. Default: all. none turns the folder off.",
    ),
) -> None:
    """Add a scan folder. Same as Add folder in the UI."""
    settings = _settings()
    spots = _spot_dicts(settings)
    idx = match_spot(spots, path)
    try:
        chosen = parse_kinds_arg(kinds, default_all=True)
    except ValueError as exc:
        _fail(exc)
    if idx >= 0:
        spots[idx]["kinds"] = chosen
        spots[idx]["path"] = path
    else:
        spots.append({"path": path, "kinds": chosen})
    _save_spots(settings, spots)


@spots_app.command("remove")
def spots_remove(
    path: str = typer.Argument(..., help="Folder to drop from the scan list."),
) -> None:
    """Remove a scan folder."""
    settings = _settings()
    spots = _spot_dicts(settings)
    idx = match_spot(spots, path)
    if idx < 0:
        _fail(ValueError(f"not a scan spot: {path}"))
    spots.pop(idx)
    _save_spots(settings, spots)


@spots_app.command("kinds")
def spots_kinds(
    path: str = typer.Argument(..., help="Existing scan folder."),
    kinds: str = typer.Argument(
        ...,
        help="Comma-separated kinds, or none to keep the folder but skip every artefact.",
    ),
) -> None:
    """Set which artefact kinds a folder contributes."""
    settings = _settings()
    spots = _spot_dicts(settings)
    idx = match_spot(spots, path)
    if idx < 0:
        _fail(ValueError(f"not a scan spot: {path}"))
    try:
        spots[idx]["kinds"] = parse_kinds_arg(kinds)
    except ValueError as exc:
        _fail(exc)
    _save_spots(settings, spots)


@spots_app.command("reset")
def spots_reset() -> None:
    """Restore ~/.claude and ~/.cursor with every kind on."""
    settings = _settings()
    spots = [{"path": s.path, "kinds": list(s.kinds)} for s in default_scan_spots()]
    _save_spots(settings, spots, must_exist=False)


@scope_app.callback(invoke_without_command=True)
def scope_root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        _echo_scope(_settings())


@scope_app.command("list")
def scope_list() -> None:
    """Print the current scan limit, if any."""
    _echo_scope(_settings())


@scope_app.command("add")
def scope_add(
    path: str = typer.Argument(..., help="Directory to include in this scan."),
) -> None:
    """Limit later scans to this folder (repeatable). Same as Limit to folder in the UI."""
    settings = _settings()
    paths = list(settings.scan.scope)
    paths.append(path)
    try:
        value = persist_scan_scope(paths, config_path=settings.config_file_path())
    except ValueError as exc:
        _fail(exc)
    settings.scan.scope = value
    _echo_scope(settings)


@scope_app.command("clear")
def scope_clear() -> None:
    """Scan every configured spot again."""
    settings = _settings()
    persist_scan_scope([], config_path=settings.config_file_path())
    settings.scan.scope = []
    _echo_scope(settings)


@app.callback()
def _main() -> None:
    """Prompt Doctor."""
