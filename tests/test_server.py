from fastapi.testclient import TestClient

from prompt_doctor import service
from prompt_doctor.audit import persist_audit
from prompt_doctor.db import connect, init_db
from prompt_doctor.scan import content_hash
from prompt_doctor.server import create_app
from tests.conftest import make_settings


def test_health_and_inbox_empty(tmp_path):
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))
    assert client.get("/api/health").json()["ok"] is True
    inbox = client.get("/api/inbox").json()
    assert inbox["items"] == []
    page = client.get("/")
    assert page.status_code == 200
    assert "Prompt Doctor" in page.text
    assert 'id="progress"' in page.text
    assert 'id="pause-job"' in page.text
    assert 'id="follow-latest"' in page.text
    assert 'id="follow-latest-tip"' in page.text
    assert "jumps to each file" in page.text
    assert 'id="model-picks"' in page.text
    assert 'id="bench"' in page.text
    assert 'id="tabs"' in page.text
    assert "Benchmark" in page.text
    assert "Run audit" in page.text
    assert "Shift-click to re-score everything regardless" in page.text
    assert 'id="spots-table"' in page.text
    assert 'id="spots-body"' in page.text
    assert "Scan spots" in page.text
    assert "Limit to folder" in page.text
    assert 'id="apply-all"' in page.text
    assert 'id="apply-fails"' in page.text
    assert "Measure after apply" in page.text
    assert "Project folder" in page.text
    assert ">cwd<" not in page.text.lower()
    assert 'id="bench-baseline"' in page.text
    assert 'id="bench-generate"' in page.text


def test_settings_models_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))
    got = client.get("/api/settings").json()
    assert got["enabled"] == ["fable-5", "opus-5", "sonnet-5", "grok-4.6", "haiku-4.5"]
    put = client.put("/api/settings/models", json={"enabled": ["opus-5", "grok-4.6"]})
    assert put.status_code == 200
    assert put.json()["enabled"] == ["opus-5", "grok-4.6"]
    assert settings.models.enabled == ["opus-5", "grok-4.6"]
    again = client.get("/api/settings").json()
    assert again["enabled"] == ["opus-5", "grok-4.6"]
    empty = client.put("/api/settings/models", json={"enabled": []})
    assert empty.status_code == 400
    unknown = client.put("/api/settings/models", json={"enabled": ["not-a-model"]})
    assert unknown.status_code == 400
    # live settings must not have been clobbered by the rejected writes
    assert settings.models.enabled == ["opus-5", "grok-4.6"]


def test_job_progress_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        job_id = service.start_job(settings, "audit")
        service.update_job(
            settings,
            job_id,
            {"total": 10, "done": 3, "remaining": 7, "current": "kafka-diagnostics"},
        )
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "running"
        assert job["detail"]["done"] == 3
        assert job["detail"]["current"] == "kafka-diagnostics"
        running = client.get("/api/jobs?status=running").json()
        assert running["items"][0]["id"] == job_id


def test_audit_rejects_empty_artifact_ids(tmp_path):
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))
    res = client.post("/api/jobs/audit", json={"artifact_ids": []})
    assert res.status_code == 400


def _seed_named_prompt(settings, path, *, artifact_id, name, text, old_text, kind="prompt"):
    db = settings.db_path()
    init_db(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    artifact = {
        "id": artifact_id,
        "kind": kind,
        "path": str(path),
        "name": name,
    }
    with connect(db) as conn:
        conn.execute(
            """
            INSERT INTO artifacts (id, kind, path, name, content_hash, last_scanned_at)
            VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
            """,
            (artifact["id"], artifact["kind"], artifact["path"], artifact["name"], content_hash(text)),
        )
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="sonnet",
        payload={
            "scores": {},
            "findings": [
                {
                    "rule_id": "trim",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop marker",
                    "why": "test",
                    "old_text": old_text,
                    "new_text": "",
                }
            ],
        },
        file_text=text,
    )
    return artifact


def test_stack_apply_writes_every_file_with_that_name(tmp_path):
    settings = make_settings(tmp_path)
    one = tmp_path / "repo-a" / "CLAUDE.md"
    two = tmp_path / "repo-b" / "CLAUDE.md"
    other = tmp_path / "repo-c" / "AGENTS.md"
    _seed_named_prompt(
        settings, one, artifact_id="a1", name="CLAUDE.md", text="keep\nkill-a\n", old_text="kill-a\n"
    )
    _seed_named_prompt(
        settings, two, artifact_id="a2", name="CLAUDE.md", text="keep\nkill-b\n", old_text="kill-b\n"
    )
    _seed_named_prompt(
        settings, other, artifact_id="a3", name="AGENTS.md", text="keep\nkill-c\n", old_text="kill-c\n"
    )
    client = TestClient(create_app(settings))
    inbox = client.get("/api/inbox").json()["items"]
    assert {item["name"] for item in inbox} == {"CLAUDE.md", "AGENTS.md"}
    missing = client.post("/api/stacks/apply", json={"name": ""})
    assert missing.status_code == 400
    result = client.post("/api/stacks/apply", json={"name": "CLAUDE.md"}).json()
    assert len(result["applied"]) == 2
    assert result["failed"] == []
    assert "kill-a" not in one.read_text()
    assert "kill-b" not in two.read_text()
    assert "kill-c" in other.read_text()
    left = {item["name"] for item in client.get("/api/inbox").json()["items"]}
    assert left == {"AGENTS.md"}
    shown = client.get("/api/inbox", params={"include_applied": True}).json()["items"]
    by_name = {item["name"]: item for item in shown}
    assert "CLAUDE.md" in by_name
    assert by_name["CLAUDE.md"]["pending_count"] == 0
    assert by_name["CLAUDE.md"]["applied_count"] >= 1
    assert by_name["AGENTS.md"]["pending_count"] >= 1


def test_inbox_apply_writes_every_kind(tmp_path):
    settings = make_settings(tmp_path)
    prompt = tmp_path / "repo-a" / "CLAUDE.md"
    skill = tmp_path / "repo-b" / "kafire" / "SKILL.md"
    memory = tmp_path / "repo-c" / "memory" / "MEMORY.md"
    _seed_named_prompt(
        settings, prompt, artifact_id="a1", name="CLAUDE.md", text="keep\nkill-a\n", old_text="kill-a\n"
    )
    _seed_named_prompt(
        settings,
        skill,
        artifact_id="a2",
        name="kafire",
        kind="skill",
        text="keep\nkill-b\n",
        old_text="kill-b\n",
    )
    _seed_named_prompt(
        settings,
        memory,
        artifact_id="a3",
        name="memory",
        kind="memory",
        text="keep\nkill-c\n",
        old_text="kill-c\n",
    )
    client = TestClient(create_app(settings))
    stats = client.get("/api/stats").json()
    assert stats["reviewable"] == 3
    filtered = client.get("/api/inbox", params={"kind": "prompt"}).json()["items"]
    assert {item["name"] for item in filtered} == {"CLAUDE.md"}
    result = client.post("/api/inbox/apply").json()
    assert len(result["applied"]) == 3
    assert result["failed"] == []
    assert "kill-a" not in prompt.read_text()
    assert "kill-b" not in skill.read_text()
    assert "kill-c" not in memory.read_text()
    assert client.get("/api/inbox").json()["items"] == []
    assert client.get("/api/stats").json()["reviewable"] == 0


def test_artifact_apply_without_ids_applies_every_finding_on_that_file(tmp_path):
    settings = make_settings(tmp_path)
    path = tmp_path / "solo" / "CLAUDE.md"
    db = settings.db_path()
    init_db(db)
    path.parent.mkdir(parents=True)
    path.write_text("keep\nkill-a\nkill-b\n")
    artifact = {
        "id": "solo",
        "kind": "prompt",
        "path": str(path),
        "name": "CLAUDE.md",
    }
    with connect(db) as conn:
        conn.execute(
            """
            INSERT INTO artifacts (id, kind, path, name, content_hash, last_scanned_at)
            VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
            """,
            (artifact["id"], artifact["kind"], artifact["path"], artifact["name"], content_hash(path.read_text())),
        )
    persist_audit(
        db,
        artifact=artifact,
        pack_id="seed",
        judge_model="sonnet",
        payload={
            "scores": {},
            "findings": [
                {
                    "rule_id": "trim-a",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop a",
                    "why": "test",
                    "old_text": "kill-a\n",
                    "new_text": "",
                },
                {
                    "rule_id": "trim-b",
                    "models": [],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "drop b",
                    "why": "test",
                    "old_text": "kill-b\n",
                    "new_text": "",
                },
            ],
        },
        file_text=path.read_text(),
    )
    client = TestClient(create_app(settings))
    result = client.post("/api/artifacts/solo/apply", json={}).json()
    assert len(result["applied"]) == 2
    assert result["failed"] == []
    text = path.read_text()
    assert "kill-a" not in text
    assert "kill-b" not in text
    assert "keep" in text
