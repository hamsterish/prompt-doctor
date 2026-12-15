from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    content_hash TEXT,
    last_scanned_at TEXT,
    last_audited_at TEXT,
    last_pack_id TEXT
);

CREATE TABLE IF NOT EXISTS rule_packs (
    id TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    yaml TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audits (
    id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    scores_json TEXT NOT NULL,
    judge_model TEXT NOT NULL,
    FOREIGN KEY(artifact_id) REFERENCES artifacts(id)
);

CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    audit_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    models_json TEXT NOT NULL,
    axis TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    why TEXT NOT NULL,
    source_url TEXT,
    old_text TEXT NOT NULL,
    new_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_at TEXT,
    backup_path TEXT,
    FOREIGN KEY(audit_id) REFERENCES audits(id),
    FOREIGN KEY(artifact_id) REFERENCES artifacts(id)
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS bench_runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    arm TEXT NOT NULL,
    cwd TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    repeats INTEGER NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT,
    job_id TEXT
);

CREATE TABLE IF NOT EXISTS bench_samples (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    topic_title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    is_warmup INTEGER NOT NULL,
    duration_ms INTEGER,
    duration_api_ms INTEGER,
    num_turns INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_input_tokens INTEGER,
    cache_creation_input_tokens INTEGER,
    cost_usd REAL,
    word_count INTEGER,
    error TEXT,
    result_excerpt TEXT,
    model_ids TEXT,
    FOREIGN KEY(run_id) REFERENCES bench_runs(id)
);

CREATE TABLE IF NOT EXISTS compare_runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    arm TEXT NOT NULL,
    baseline_id TEXT,
    description TEXT NOT NULL,
    cwd TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    repeats INTEGER NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT,
    topics_json TEXT,
    job_id TEXT
);

CREATE TABLE IF NOT EXISTS compare_samples (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    topic_title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    is_warmup INTEGER NOT NULL,
    duration_ms INTEGER,
    duration_api_ms INTEGER,
    num_turns INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_input_tokens INTEGER,
    cache_creation_input_tokens INTEGER,
    cost_usd REAL,
    word_count INTEGER,
    error TEXT,
    result_excerpt TEXT,
    model_ids TEXT,
    FOREIGN KEY(run_id) REFERENCES compare_runs(id)
);
"""


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path) -> None:
    with connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        # Databases made before model_ids existed.
        for table in ("bench_samples", "compare_samples"):
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if "model_ids" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN model_ids TEXT")


def row_to_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    for key in ("models_json", "scores_json", "sources_json"):
        if data.get(key):
            data[key.replace("_json", "")] = json.loads(data[key])
    return data
