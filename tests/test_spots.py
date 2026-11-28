from pathlib import Path

from fastapi.testclient import TestClient

from prompt_doctor import service
from prompt_doctor.config import ScanConfig, load_settings, persist_scan_spots, resolved_spots
from prompt_doctor.scan import KIND_PROMPT, KIND_SKILL, scan_spots, scoped_scan_spots
from prompt_doctor.server import create_app
from tests.conftest import make_settings


def _tree(tmp_path: Path) -> dict[str, Path]:
    skill = tmp_path / "claude" / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# demo\n")
    prompt = tmp_path / "claude" / "CLAUDE.md"
    prompt.write_text("voice\n")
    memory = tmp_path / "claude" / "projects" / "x" / "memory" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("note\n")
    lesson = tmp_path / "claude" / "lessons" / "dns.md"
    lesson.parent.mkdir()
    lesson.write_text("dns\n")
    return {"skill": skill, "prompt": prompt, "memory": memory, "lesson": lesson}


def test_default_spots_are_claude_and_cursor():
    spots = resolved_spots(ScanConfig())
    assert [(s.path, s.kinds) for s in spots] == [
        ("~/.claude", ["skill", "prompt", "memory", "lesson"]),
        ("~/.cursor", ["skill", "prompt", "memory", "lesson"]),
    ]


def test_parse_kinds_arg_none_and_csv():
    from prompt_doctor.config import KIND_IDS, parse_kinds_arg

    assert parse_kinds_arg(None, default_all=True) == list(KIND_IDS)
    assert parse_kinds_arg("none") == []
    assert parse_kinds_arg("skill, memory") == ["skill", "memory"]


def test_resolved_spots_merge_old_lists():
    cfg = ScanConfig(
        skills=["~/.claude/skills"],
        prompts=["~/.claude/CLAUDE.md"],
        memories=["~/.claude/projects"],
        projects=[],
        spots=[],
    )
    spots = resolved_spots(cfg)
    by_path = {s.path: s.kinds for s in spots}
    assert by_path["~/.claude/skills"] == ["skill"]
    assert by_path["~/.claude/CLAUDE.md"] == ["prompt"]
    assert by_path["~/.claude/projects"] == ["memory"]


def test_resolved_spots_explicit_wins():
    cfg = ScanConfig(
        skills=["~/.claude/skills"],
        spots=[{"path": "~/.claude", "kinds": ["skill", "memory", "lesson"]}],
    )
    spots = resolved_spots(cfg)
    assert len(spots) == 1
    assert spots[0].path == "~/.claude"
    assert spots[0].kinds == ["skill", "memory", "lesson"]


def test_scan_spots_honours_kinds(tmp_path: Path):
    files = _tree(tmp_path)
    found = scan_spots(
        [(tmp_path / "claude", frozenset({"skill", "memory", "lesson"}))],
        exclude_globs=["**/node_modules/**"],
    )
    kinds = {a.kind for a in found}
    paths = {a.path for a in found}
    assert KIND_SKILL in kinds
    assert KIND_PROMPT not in kinds
    assert files["skill"].resolve() in paths
    assert files["prompt"].resolve() not in paths
    assert files["memory"].resolve() in paths
    assert files["lesson"].resolve() in paths


def test_upsert_scan_uses_spot_kinds(tmp_path: Path):
    _tree(tmp_path)
    settings = make_settings(
        tmp_path,
        spots=[{"path": str(tmp_path / "claude"), "kinds": ["skill", "lesson"]}],
    )
    result = service.upsert_scan(settings)
    assert result["kinds"].get("skill") == 1
    assert result["kinds"].get("lesson") == 1
    assert "prompt" not in result["kinds"]
    assert "memory" not in result["kinds"]
    stats = service.stats(settings)
    assert any(s["path"] == str(tmp_path / "claude") for s in stats["spots"])


def test_persist_spots_roundtrip(tmp_path: Path):
    folder = tmp_path / "claude"
    folder.mkdir()
    (folder / "CLAUDE.md").write_text("x")
    config = tmp_path / "config.yaml"
    saved = persist_scan_spots(
        [{"path": str(folder), "kinds": ["skill", "memory", "lesson"]}],
        config_path=config,
    )
    assert saved[0]["kinds"] == ["skill", "memory", "lesson"]
    loaded = load_settings(config)
    spots = resolved_spots(loaded.scan)
    assert len(spots) == 1
    assert spots[0].kinds == ["skill", "memory", "lesson"]


def test_scoped_scan_spots_inherits_kinds(tmp_path: Path):
    files = _tree(tmp_path)
    nested = tmp_path / "claude" / "skills"
    jobs = scoped_scan_spots(
        [(tmp_path / "claude", frozenset({"skill", "memory", "lesson"}))],
        nested,
    )
    found = scan_spots(jobs, exclude_globs=[])
    paths = {a.path for a in found}
    assert files["skill"].resolve() in paths
    assert files["prompt"].resolve() not in paths


def test_spots_api(tmp_path: Path):
    folder = tmp_path / "repo"
    folder.mkdir()
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))
    got = client.get("/api/settings").json()
    assert got["spots"] == []
    put = client.put(
        "/api/settings/spots",
        json={"spots": [{"path": str(folder), "kinds": ["skill", "memory"]}]},
    )
    assert put.status_code == 200
    body = put.json()
    assert body["spots"][0]["kinds"] == ["skill", "memory"]
    assert settings.scan.spots[0].kinds == ["skill", "memory"]
    missing = client.put(
        "/api/settings/spots",
        json={"spots": [{"path": str(tmp_path / "nope"), "kinds": ["skill"]}]},
    )
    assert missing.status_code == 400
    bad = client.put(
        "/api/settings/spots",
        json={"spots": [{"path": str(folder), "kinds": ["widgets"]}]},
    )
    assert bad.status_code == 400
