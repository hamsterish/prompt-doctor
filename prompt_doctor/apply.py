from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from prompt_doctor.db import connect


def iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ApplyError(RuntimeError):
    pass


def backup_file(src: Path, backup_dir: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    safe = "__".join(src.parts[-4:]).replace("/", "__")
    dest = backup_dir / f"{stamp}__{safe}"
    dest.write_text(src.read_text())
    return dest


def apply_finding(
    db_path: Path,
    finding_id: str,
    *,
    backup_dir: Path,
    edited_new_text: str | None = None,
) -> dict:
    with connect(db_path) as conn:
        finding = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
        if not finding:
            raise ApplyError(f"finding {finding_id} not found")
        if finding["status"] not in {"pending", "snoozed"}:
            raise ApplyError(f"finding is {finding['status']}, not applyable")
        artifact = conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (finding["artifact_id"],)
        ).fetchone()
        if not artifact:
            raise ApplyError("artifact missing")
        path = Path(artifact["path"])
        if not path.exists():
            raise ApplyError(f"file gone: {path}")
        original = path.read_text()
        old = finding["old_text"]
        new = edited_new_text if edited_new_text is not None else finding["new_text"]
        if old:
            if original.count(old) != 1:
                raise ApplyError(
                    "can't apply cleanly: the quoted text no longer matches the file once "
                    f"(found {original.count(old)} times). Re-audit this file."
                )
            updated = original.replace(old, new, 1)
        else:
            updated = new
        backup = backup_file(path, backup_dir)
        path.write_text(updated)
        now = iso_now()
        conn.execute(
            "UPDATE findings SET status = 'applied', decided_at = ?, backup_path = ? WHERE id = ?",
            (now, str(backup), finding_id),
        )
        # other pending findings whose quote no longer exists are stale
        others = conn.execute(
            "SELECT id, old_text FROM findings WHERE artifact_id = ? AND id != ? AND status IN ('pending', 'snoozed')",
            (finding["artifact_id"], finding_id),
        ).fetchall()
        stale_ids = []
        for other in others:
            quoted = other["old_text"]
            if quoted and quoted not in updated:
                conn.execute(
                    "UPDATE findings SET status = 'stale', decided_at = ? WHERE id = ?",
                    (now, other["id"]),
                )
                stale_ids.append(other["id"])
        return {
            "path": str(path),
            "backup_path": str(backup),
            "stale_ids": stale_ids,
            "finding_id": finding_id,
        }


def _apply_target(db_path: Path, finding_id: str) -> dict:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT f.id AS finding_id, f.title, f.rule_id, f.status,
                   a.id AS artifact_id, a.name, a.path, a.kind
            FROM findings f
            JOIN artifacts a ON a.id = f.artifact_id
            WHERE f.id = ?
            """,
            (finding_id,),
        ).fetchone()
    if not row:
        return {"finding_id": finding_id, "title": "", "rule_id": "", "status": "",
                "artifact_id": "", "name": "", "path": "", "kind": ""}
    return dict(row)


def apply_many(
    db_path: Path,
    finding_ids: list[str],
    *,
    backup_dir: Path,
) -> dict:
    applied: list[str] = []
    failed: list[dict] = []
    stale: list[str] = []
    stale_rows: list[dict] = []
    seen_stale: set[str] = set()
    for finding_id in finding_ids:
        info = _apply_target(db_path, finding_id)
        if info.get("status") == "stale":
            if finding_id not in seen_stale:
                seen_stale.add(finding_id)
                stale.append(finding_id)
                stale_rows.append(
                    {
                        **info,
                        "error": "another apply on this file already changed the quoted text",
                    }
                )
            continue
        try:
            result = apply_finding(db_path, finding_id, backup_dir=backup_dir)
        except ApplyError as exc:
            failed.append({**info, "error": str(exc)})
            continue
        applied.append(finding_id)
        for stale_id in result.get("stale_ids") or []:
            stale.append(stale_id)
            if stale_id in seen_stale:
                continue
            seen_stale.add(stale_id)
            stale_rows.append(
                {
                    **_apply_target(db_path, stale_id),
                    "error": "another apply on this file already changed the quoted text",
                }
            )
    return {
        "applied": applied,
        "failed": failed,
        "stale_ids": stale,
        "stale": stale_rows,
    }


def skip_finding(db_path: Path, finding_id: str, *, status: str = "skipped") -> None:
    if status not in {"skipped", "snoozed"}:
        raise ApplyError(f"bad status {status}")
    with connect(db_path) as conn:
        finding = conn.execute("SELECT id FROM findings WHERE id = ?", (finding_id,)).fetchone()
        if not finding:
            raise ApplyError(f"finding {finding_id} not found")
        conn.execute(
            "UPDATE findings SET status = ?, decided_at = ? WHERE id = ?",
            (status, iso_now(), finding_id),
        )


def undo_finding(db_path: Path, finding_id: str) -> dict:
    with connect(db_path) as conn:
        finding = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
        if not finding:
            raise ApplyError(f"finding {finding_id} not found")
        if finding["status"] != "applied" or not finding["backup_path"]:
            raise ApplyError("nothing to undo")
        artifact = conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (finding["artifact_id"],)
        ).fetchone()
        backup = Path(finding["backup_path"])
        if not backup.exists():
            raise ApplyError(f"backup gone: {backup}")
        Path(artifact["path"]).write_text(backup.read_text())
        conn.execute(
            "UPDATE findings SET status = 'pending', decided_at = NULL WHERE id = ?",
            (finding_id,),
        )
        return {"path": artifact["path"], "restored_from": str(backup)}
