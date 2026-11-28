from pathlib import Path

from prompt_doctor.apply import apply_finding, skip_finding, undo_finding
from prompt_doctor.audit import persist_audit
from prompt_doctor.db import init_db
from prompt_doctor.scan import content_hash


def _seed_artifact(db: Path, file_path: Path, text: str) -> dict:
    init_db(db)
    from prompt_doctor.db import connect

    artifact = {
        "id": "skill-abc",
        "kind": "skill",
        "path": str(file_path),
        "name": "demo",
    }
    with connect(db) as conn:
        conn.execute(
            """
            INSERT INTO artifacts (id, kind, path, name, content_hash, last_scanned_at)
            VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
            """,
            (artifact["id"], artifact["kind"], artifact["path"], artifact["name"], content_hash(text)),
        )
    return artifact


def test_apply_replaces_once_and_undoes(tmp_path: Path):
    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("alpha\nverify with a subagent\nomega\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="claude-opus-5",
        payload={
            "scores": {
                "fable-5": {"efficiency": 80, "bug": 80},
                "opus-5": {"efficiency": 40, "bug": 80},
                "sonnet-5": {"efficiency": 80, "bug": 80},
                "grok-4.6": {"efficiency": 80, "bug": 80},
            },
            "findings": [
                {
                    "rule_id": "opus-5/no-extra-verify",
                    "models": ["opus-5"],
                    "axis": "efficiency",
                    "severity": "high",
                    "title": "drop extra verify",
                    "why": "Opus 5 already verifies.",
                    "old_text": "verify with a subagent\n",
                    "new_text": "",
                }
            ],
        },
        file_text=target.read_text(),
    )
    from prompt_doctor.db import connect

    with connect(db) as conn:
        finding_id = conn.execute("SELECT id FROM findings").fetchone()["id"]

    backups = tmp_path / "backups"
    backups.mkdir()
    result = apply_finding(db, finding_id, backup_dir=backups)
    assert "verify with a subagent" not in target.read_text()
    assert Path(result["backup_path"]).exists()
    undo_finding(db, finding_id)
    assert "verify with a subagent" in target.read_text()


def test_skip_finding(tmp_path: Path):
    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("keep me\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="claude-opus-5",
        payload={
            "scores": {
                "fable-5": {"efficiency": 90, "bug": 90},
                "opus-5": {"efficiency": 90, "bug": 90},
                "sonnet-5": {"efficiency": 90, "bug": 90},
                "grok-4.6": {"efficiency": 90, "bug": 90},
            },
            "findings": [
                {
                    "rule_id": "shared/be-clear-and-direct",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "nudge",
                    "why": "optional",
                    "old_text": "keep me\n",
                    "new_text": "keep me, clearly.\n",
                }
            ],
        },
        file_text=target.read_text(),
    )
    from prompt_doctor.db import connect

    with connect(db) as conn:
        finding_id = conn.execute("SELECT id FROM findings").fetchone()["id"]
    skip_finding(db, finding_id)
    assert target.read_text() == "keep me\n"
    with connect(db) as conn:
        assert conn.execute("SELECT status FROM findings").fetchone()["status"] == "skipped"


def test_apply_many_applies_in_order(tmp_path: Path):
    from prompt_doctor.apply import apply_many
    from prompt_doctor.db import connect

    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("alpha\nbeta\nomega\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="sonnet",
        payload={
            "scores": {
                "fable-5": {"efficiency": 80, "bug": 80},
                "opus-5": {"efficiency": 80, "bug": 80},
                "sonnet-5": {"efficiency": 80, "bug": 80},
                "grok-4.6": {"efficiency": 80, "bug": 80},
            },
            "findings": [
                {
                    "rule_id": "a",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop alpha",
                    "why": "x",
                    "old_text": "alpha\n",
                    "new_text": "",
                },
                {
                    "rule_id": "b",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop omega",
                    "why": "x",
                    "old_text": "omega\n",
                    "new_text": "",
                },
            ],
        },
        file_text=target.read_text(),
    )
    with connect(db) as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM findings ORDER BY title")]
    backups = tmp_path / "backups"
    backups.mkdir()
    result = apply_many(db, ids, backup_dir=backups)
    assert len(result["applied"]) == 2
    assert result["failed"] == []
    assert result["stale"] == []
    assert target.read_text() == "beta\n"


def test_apply_many_failed_rows_name_the_file(tmp_path: Path):
    from prompt_doctor.apply import apply_many
    from prompt_doctor.db import connect

    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("alpha\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="sonnet",
        payload={
            "scores": {
                "fable-5": {"efficiency": 80, "bug": 80},
                "opus-5": {"efficiency": 80, "bug": 80},
                "sonnet-5": {"efficiency": 80, "bug": 80},
                "grok-4.6": {"efficiency": 80, "bug": 80},
            },
            "findings": [
                {
                    "rule_id": "a",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop alpha",
                    "why": "x",
                    "old_text": "alpha\n",
                    "new_text": "",
                }
            ],
        },
        file_text=target.read_text(),
    )
    target.write_text("changed\n")
    with connect(db) as conn:
        finding_id = conn.execute("SELECT id FROM findings").fetchone()["id"]
    backups = tmp_path / "backups"
    backups.mkdir()
    result = apply_many(db, [finding_id], backup_dir=backups)
    assert result["applied"] == []
    assert len(result["failed"]) == 1
    row = result["failed"][0]
    assert row["path"] == str(target)
    assert row["name"] == "demo"
    assert row["title"] == "drop alpha"
    assert row["artifact_id"] == "skill-abc"
    assert "cleanly" in row["error"]


def test_apply_many_sibling_stale_is_not_failed(tmp_path: Path):
    from prompt_doctor.apply import apply_many
    from prompt_doctor.db import connect

    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("hello world\nkeep\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="sonnet",
        payload={
            "scores": {
                "fable-5": {"efficiency": 80, "bug": 80},
                "opus-5": {"efficiency": 80, "bug": 80},
                "sonnet-5": {"efficiency": 80, "bug": 80},
                "grok-4.6": {"efficiency": 80, "bug": 80},
            },
            "findings": [
                {
                    "rule_id": "a",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "replace the line",
                    "why": "x",
                    "old_text": "hello world\n",
                    "new_text": "hello\n",
                },
                {
                    "rule_id": "b",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "tweak world",
                    "why": "x",
                    "old_text": "world",
                    "new_text": "there",
                },
            ],
        },
        file_text=target.read_text(),
    )
    with connect(db) as conn:
        ids = {
            row["title"]: row["id"]
            for row in conn.execute("SELECT id, title FROM findings")
        }
    backups = tmp_path / "backups"
    backups.mkdir()
    result = apply_many(
        db,
        [ids["replace the line"], ids["tweak world"]],
        backup_dir=backups,
    )
    assert len(result["applied"]) == 1
    assert result["failed"] == []
    assert len(result["stale"]) == 1
    row = result["stale"][0]
    assert row["path"] == str(target)
    assert row["name"] == "demo"
    assert row["title"] == "tweak world"
    assert "already changed" in row["error"]
    assert target.read_text() == "hello\nkeep\n"


def test_drops_finding_when_quote_missing(tmp_path: Path):
    db = tmp_path / "db.sqlite"
    target = tmp_path / "SKILL.md"
    target.write_text("hello\n")
    artifact = _seed_artifact(db, target, target.read_text())
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="claude-opus-5",
        payload={
            "scores": {
                "fable-5": {"efficiency": 90, "bug": 90},
                "opus-5": {"efficiency": 90, "bug": 90},
                "sonnet-5": {"efficiency": 90, "bug": 90},
                "grok-4.6": {"efficiency": 90, "bug": 90},
            },
            "findings": [
                {
                    "rule_id": "x",
                    "models": ["opus-5"],
                    "axis": "bug",
                    "severity": "high",
                    "title": "ghost",
                    "why": "not in file",
                    "old_text": "this string is not in the file",
                    "new_text": "nope",
                }
            ],
        },
        file_text=target.read_text(),
    )
    from prompt_doctor.db import connect

    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM findings").fetchone()["n"] == 0
