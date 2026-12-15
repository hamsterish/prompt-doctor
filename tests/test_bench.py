from fastapi.testclient import TestClient

from prompt_doctor.bench import (
    compare_summaries,
    extract_cli_metrics,
    median,
    run_bench,
    summarize_samples,
)
from prompt_doctor.config import BenchConfig, persist_bench
from prompt_doctor.compare import CLI_ALIASES, resolve_agent_model, run_compare
from prompt_doctor.compare import load_run as load_compare_run
from prompt_doctor.db import connect, init_db
from prompt_doctor.models import CATALOG_IDS
from prompt_doctor.server import create_app
from tests.conftest import make_settings


def test_extract_cli_metrics_from_result_wrapper():
    raw = """
    {
      "type": "result",
      "is_error": false,
      "duration_ms": 4120,
      "duration_api_ms": 3800,
      "num_turns": 3,
      "total_cost_usd": 0.12,
      "usage": {
        "input_tokens": 80,
        "output_tokens": 200,
        "cache_read_input_tokens": 14000,
        "cache_creation_input_tokens": 900
      },
      "result": "The cluster looks fine. ISR is full."
    }
    """
    data = extract_cli_metrics(raw)
    assert data["duration_ms"] == 4120
    assert data["num_turns"] == 3
    assert data["input_tokens"] == 80
    assert data["cache_read_input_tokens"] == 14000
    assert data["word_count"] == 7
    assert "ISR" in data["result_excerpt"]


def test_median_and_compare():
    assert median([3, 1, 2]) == 2
    assert median([1, 2]) == 1.5
    before = summarize_samples(
        [
            {
                "topic_id": "kafka-health",
                "topic_title": "Kafka health",
                "is_warmup": 0,
                "error": None,
                "duration_ms": 5000,
                "input_tokens": 10000,
                "output_tokens": 400,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 8000,
                "num_turns": 4,
                "cost_usd": 0.2,
                "word_count": 90,
                "duration_api_ms": 4000,
            },
            {
                "topic_id": "kafka-health",
                "topic_title": "Kafka health",
                "is_warmup": 1,
                "error": None,
                "duration_ms": 99999,
                "input_tokens": 1,
            },
        ]
    )
    after = summarize_samples(
        [
            {
                "topic_id": "kafka-health",
                "topic_title": "Kafka health",
                "is_warmup": 0,
                "error": None,
                "duration_ms": 4000,
                "input_tokens": 7000,
                "output_tokens": 350,
                "cache_read_input_tokens": 2000,
                "cache_creation_input_tokens": 1000,
                "num_turns": 3,
                "cost_usd": 0.1,
                "word_count": 80,
                "duration_api_ms": 3000,
            }
        ]
    )
    rows = compare_summaries(before, after)
    assert len(rows) == 1
    assert rows[0]["input_tokens"]["delta"] == -3000
    assert rows[0]["duration_ms"]["before"] == 5000


def test_run_bench_skips_warmup_and_can_resume(tmp_path):
    db = tmp_path / "pd.db"
    init_db(db)
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs["prompt"])
        return {
            "duration_ms": 1000 + len(calls),
            "duration_api_ms": 900,
            "num_turns": 2,
            "input_tokens": 500,
            "output_tokens": 40,
            "cache_read_input_tokens": 0 if len(calls) == 1 else 400,
            "cache_creation_input_tokens": 400 if len(calls) == 1 else 0,
            "cost_usd": 0.01,
            "word_count": 12,
            "result_excerpt": "ok",
        }

    topics = [{"id": "t1", "title": "One", "prompt": "hello there"}]
    first = run_bench(
        db_path=db,
        arm="baseline",
        cwd=str(tmp_path),
        model="sonnet",
        effort="high",
        repeats=2,
        topics=topics,
        invoke=invoke,
    )
    assert first["status"] == "ok"
    assert first["done"] == 3
    assert len(calls) == 3
    again = run_bench(
        db_path=db,
        arm="baseline",
        cwd=str(tmp_path),
        model="sonnet",
        effort="high",
        repeats=2,
        topics=topics,
        resume_run_id=first["run_id"],
        invoke=invoke,
    )
    assert again["done"] == 3
    assert len(calls) == 3


def test_bench_settings_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    dumped = persist_bench(
        cwd=str(tmp_path),
        repeats=2,
        topics=[{"title": "Ping", "prompt": "just checking in"}],
        config_path=settings.config_file_path(),
    )
    assert dumped["repeats"] == 2
    assert dumped["topics"][0]["prompt"] == "just checking in"
    client = TestClient(create_app(settings))
    saved = client.put(
        "/api/bench",
        json={"cwd": str(tmp_path), "repeats": 1, "topics": dumped["topics"]},
    )
    assert saved.status_code == 200
    got = client.get("/api/bench").json()
    assert got["repeats"] == 1
    assert got["cwd"] == str(tmp_path)
    assert got["topics"][0]["id"]
    assert got["topics"][0]["prompt"]
    assert got["rows"] == []


def test_bench_resume_without_open_run(tmp_path):
    settings = make_settings(tmp_path)
    persist_bench(cwd=str(tmp_path), config_path=settings.config_file_path())
    client = TestClient(create_app(settings))
    res = client.post("/api/jobs/bench", json={"resume": True})
    assert res.status_code == 400
    assert "paused" in res.json()["detail"].lower()


def test_bench_config_defaults_topics():
    cfg = BenchConfig()
    assert len(cfg.topics) >= 4
    assert cfg.topics[0].prompt
    blob = " ".join(topic.prompt for topic in cfg.topics).lower()
    # shipped defaults must stay generic — no machine- or user-specific paths
    assert "/users/" not in blob
    assert cfg.cwd == "."


def test_format_bench_report_single_arm_and_empty():
    from prompt_doctor.bench import format_bench_report

    empty = format_bench_report({"cwd": "/tmp/project"})
    assert "project  /tmp/project" in empty
    assert "before   not yet" in empty
    assert "after    not yet" in empty
    assert "no completed runs" in empty
    assert " cwd" not in empty

    filled = format_bench_report(
        {
            "cwd": "/tmp/project",
            "baseline": {
                "created_at": "2026-08-25T10:02:34Z",
                "status": "ok",
                "summary": {
                    "commit-voice": {
                        "title": "Commit voice",
                        "duration_ms": 6323,
                        "input_tokens": 2,
                        "output_tokens": 335,
                        "cache_read_input_tokens": 54442,
                        "num_turns": 1,
                        "cost_usd": 0.014,
                        "word_count": 138,
                    }
                },
            },
        }
    )
    assert "Commit voice" in filled
    assert "6,323" in filled
    assert "0.014" in filled


def test_metrics_name_the_model_that_answered():
    raw = '{"result": "hi", "modelUsage": {"claude-opus-5-5": {}}}'
    assert extract_cli_metrics(raw)["model_ids"] == "claude-opus-5-5"
    assert extract_cli_metrics('{"result": "hi"}')["model_ids"] is None


def test_catalog_models_run_by_full_id_not_a_moving_alias():
    assert set(CLI_ALIASES) == set(CATALOG_IDS)
    assert resolve_agent_model("opus-5") == "claude-opus-5"
    assert resolve_agent_model("opus-5.5") == "claude-opus-5-5"
    assert not {"opus", "sonnet", "haiku", "fable"} & set(CLI_ALIASES.values())


def test_compare_stores_the_model_that_answered(tmp_path):
    db = tmp_path / "pd.db"
    init_db(db)
    result = run_compare(
        db_path=db,
        arm="baseline",
        cwd=str(tmp_path),
        model="opus-5.5",
        effort="low",
        repeats=1,
        topics=[{"id": "t", "title": "T", "prompt": "q"}],
        description="note",
        invoke=lambda **kw: {"duration_ms": 1, "model_ids": kw["model"]},
    )
    samples = load_compare_run(db, result["run_id"])["samples"]
    assert {s["model_ids"] for s in samples} == {"claude-opus-5-5"}


def test_init_db_upgrades_a_database_made_before_model_ids(tmp_path):
    db = tmp_path / "pd.db"
    init_db(db)
    with connect(db) as conn:
        for table in ("bench_samples", "compare_samples"):
            conn.execute(f"ALTER TABLE {table} DROP COLUMN model_ids")
    init_db(db)
    with connect(db) as conn:
        for table in ("bench_samples", "compare_samples"):
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            assert "model_ids" in columns
