from pathlib import Path

from fastapi.testclient import TestClient

from prompt_doctor import service
from prompt_doctor.config import BenchConfig
from prompt_doctor.db import connect, init_db
from prompt_doctor.server import create_app
from prompt_doctor.topics import (
    STOP,
    collect_corpus,
    ensure_stop,
    generate_topics,
    normalize_topics,
)
from tests.conftest import make_settings


def _corpus_tree(root: Path) -> None:
    skill = root / "skills" / "kafka-diagnostics" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# kafka-diagnostics\nUse when a broker drops packets.\n")
    other = root / "skills" / "commit-voice" / "SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("# commit-voice\nShort commit messages.\n")
    (root / "CLAUDE.md").write_text("# House\nPRs are brief. Kafka lives in the core service.\n")
    mem = root / "projects" / "code" / "memory" / "MEMORY.md"
    mem.parent.mkdir(parents=True)
    mem.write_text("The team uses Kafka snapshots for customer attributes.\n")


def _settings(tmp_path: Path):
    _corpus_tree(tmp_path)
    settings = make_settings(
        tmp_path,
        skills=[str(tmp_path / "skills")],
        prompts=[str(tmp_path / "CLAUDE.md")],
        memories=[str(tmp_path / "projects")],
    )
    settings.bench = BenchConfig(cwd=str(tmp_path))
    return settings


def test_ensure_stop_appends_once():
    text = ensure_stop("Is the cluster healthy?")
    assert text.endswith(STOP)
    again = ensure_stop(text)
    assert again.count("Do not edit") == 1


def test_normalize_topics_slugs_and_caps():
    topics = normalize_topics(
        [
            {"title": "Kafka health", "prompt": "Is stage healthy?"},
            {"id": "kafka-health", "title": "Also kafka", "prompt": "ISR?"},
            {"title": "", "prompt": ""},
        ]
        + [{"title": f"T{n}", "prompt": f"Q{n}?"} for n in range(8)]
    )
    assert topics[0]["id"] == "kafka-health"
    assert topics[1]["id"] == "kafka-health-2"
    assert len(topics) == 6
    assert "Do not edit" in topics[0]["prompt"]


def test_collect_walks_when_catalog_empty(tmp_path: Path):
    settings = _settings(tmp_path)
    corpus = collect_corpus(settings)
    assert corpus["source"] == "walk"
    assert corpus["count"] >= 4
    assert "skill" in corpus["kinds"]
    assert "prompt" in corpus["kinds"]


def test_thin_corpus_keeps_defaults_without_llm(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.bench = BenchConfig(cwd=str(tmp_path))
    called = []

    def invoke(**kwargs):
        called.append(kwargs)
        raise AssertionError("should not call the model")

    result = generate_topics(settings, invoke=invoke)
    assert result["used_defaults"] is True
    assert result["source"] == "defaults"
    assert not called
    assert result["topics"][0]["id"] == "commit-voice"


def test_generate_persists_model_topics(tmp_path: Path):
    settings = _settings(tmp_path)

    def invoke(*, system, user, tool):
        assert "kafka-diagnostics" in user
        assert "submit_topics" in tool["name"]
        assert "Do not mention Prompt Doctor" in system
        return {
            "topics": [
                {
                    "id": "packet-drops",
                    "title": "Packet drops",
                    "prompt": "A broker is dropping packets. What should we check?",
                },
                {
                    "id": "commit-style",
                    "title": "Commit style",
                    "prompt": "How should this repo write commit messages?",
                },
                {
                    "id": "snapshot-path",
                    "title": "Snapshot path",
                    "prompt": "How do snapshots get to memory here?",
                },
                {
                    "id": "who-answers",
                    "title": "Who answers",
                    "prompt": "Which skill should answer a Kafka ISR question?",
                },
            ]
        }

    result = service.run_topics_job(settings, invoke=invoke)
    assert result["used_defaults"] is False
    assert len(result["topics"]) == 4
    assert "Do not edit" in result["topics"][0]["prompt"]
    saved = service.bench_config_view(settings)
    assert saved["topics"][0]["id"] == "packet-drops"


def test_catalog_beats_empty_walk(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.bench = BenchConfig(cwd=str(tmp_path))
    db = settings.db_path()
    init_db(db)
    skill = tmp_path / "only" / "stream-zk" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# zk\n")
    prompt = tmp_path / "CLAUDE.md"
    prompt.write_text("# claude\n")
    mem = tmp_path / "MEMORY.md"
    mem.write_text("# mem\n")
    lesson = tmp_path / "lessons" / "one.md"
    lesson.parent.mkdir(parents=True)
    lesson.write_text("# lesson\n")
    with connect(db) as conn:
        for kind, path, name in [
            ("skill", skill, "stream-zk"),
            ("prompt", prompt, "CLAUDE.md"),
            ("memory", mem, "memory"),
            ("lesson", lesson, "one.md"),
        ]:
            conn.execute(
                """
                INSERT INTO artifacts (id, kind, path, name, content_hash, last_scanned_at)
                VALUES (?, ?, ?, ?, 'x', '2026-01-01T00:00:00Z')
                """,
                (f"{kind}-1", kind, str(path), name),
            )
    corpus = collect_corpus(settings)
    assert corpus["source"] == "catalog"
    assert corpus["count"] == 4
    names = {item["name"] for item in corpus["items"]}
    assert "stream-zk" in names


def test_topics_job_blocked_while_audit_runs(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.bench = BenchConfig(cwd=str(tmp_path))
    with TestClient(create_app(settings)) as client:
        service.start_job(settings, "audit")
        res = client.post("/api/jobs/topics")
        assert res.status_code == 409
