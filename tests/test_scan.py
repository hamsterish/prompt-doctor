import json
from pathlib import Path

from prompt_doctor import scan
from prompt_doctor.scan import (
    KIND_GRAPH,
    KIND_LESSON,
    KIND_MEMORY,
    KIND_PROMPT,
    KIND_SKILL,
    classify,
    scan_roots,
)


def test_classify_kinds(tmp_path: Path):
    skill = tmp_path / "kafire" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("# kafire")
    memory = tmp_path / "proj" / "memory" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("lesson")
    prompt = tmp_path / "CLAUDE.md"
    prompt.write_text("voice")
    lesson = tmp_path / "lessons" / "dns.md"
    lesson.parent.mkdir()
    lesson.write_text("dns shim")
    rule = tmp_path / "rules" / "foo.mdc"
    rule.parent.mkdir()
    rule.write_text("rule")

    assert classify(skill) == KIND_SKILL
    assert classify(memory) == KIND_MEMORY
    assert classify(prompt) == KIND_PROMPT
    assert classify(lesson) == KIND_LESSON
    assert classify(rule) == KIND_PROMPT
    assert classify(tmp_path / "readme.txt") is None


def test_scan_skips_node_modules_and_self(tmp_path: Path):
    good = tmp_path / "skills" / "writing-coach" / "SKILL.md"
    good.parent.mkdir(parents=True)
    good.write_text("ok")
    junk = tmp_path / "skills" / "node_modules" / "x" / "SKILL.md"
    junk.parent.mkdir(parents=True)
    junk.write_text("nope")
    self_skill = tmp_path / "prompt-doctor" / "SKILL.md"
    self_skill.parent.mkdir()
    self_skill.write_text("skip")

    found = scan_roots([tmp_path / "skills", tmp_path], exclude_globs=["**/node_modules/**"])
    names = {a.name for a in found}
    assert "writing-coach" in names
    assert "x" not in names
    assert "prompt-doctor" not in names


def test_classify_prompt_graph_json(tmp_path: Path):
    graph = tmp_path / "pr-summary.json"
    graph.write_text(
        json.dumps(
            {
                "nodes": [
                    {"instanceConfiguration": {"prompt": "You are the diff summariser."}}
                ]
            }
        )
    )
    assert classify(graph) == KIND_GRAPH


def test_classify_non_graph_json_is_none(tmp_path: Path):
    plain = tmp_path / "config.json"
    plain.write_text(json.dumps({"a": 1}))
    assert classify(plain) is None


def test_classify_json_with_only_object_prompts_is_none(tmp_path: Path):
    graph = tmp_path / "refs-only.json"
    graph.write_text(
        json.dumps({"nodes": [{"instanceConfiguration": {"prompt": {"preset": "default"}}}]})
    )
    assert classify(graph) is None


def test_classify_invalid_json_is_none(tmp_path: Path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not valid json")
    assert classify(bad) is None


# --- cheap pre-check before the full parse (size cap + marker probe) --------


def _forbid_json_loads(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("json.loads must not be called")

    monkeypatch.setattr(scan.json, "loads", _boom)


def test_large_non_graph_json_is_not_fully_parsed(tmp_path: Path, monkeypatch):
    # A generated file (e.g. package-lock.json) well past the size cap, and
    # with no agent-graph marker anywhere in it either.
    big = tmp_path / "package-lock.json"
    padding = "x" * (scan._GRAPH_SIZE_CAP_BYTES + 1_000)
    big.write_text(json.dumps({"lockfileVersion": 3, "packages": {}, "padding": padding}))
    assert big.stat().st_size > scan._GRAPH_SIZE_CAP_BYTES
    _forbid_json_loads(monkeypatch)
    assert classify(big) is None


def test_small_json_without_marker_skips_full_parse(tmp_path: Path, monkeypatch):
    # Small enough to pass the size cap, but has no "instanceConfiguration"
    # key anywhere — the substring probe must reject it before json.loads.
    plain = tmp_path / "tsconfig.json"
    plain.write_text(json.dumps({"compilerOptions": {"strict": True}}))
    _forbid_json_loads(monkeypatch)
    assert classify(plain) is None


def test_real_graph_still_detected_through_the_guard(tmp_path: Path):
    # Small and carries the marker, so it takes the full-parse path and must
    # still classify as KIND_GRAPH — the guard must never reject a real graph.
    graph = tmp_path / "pr-summary.json"
    graph.write_text(
        json.dumps(
            {
                "nodes": [
                    {"instanceConfiguration": {"prompt": "You are the diff summariser."}}
                ]
            }
        )
    )
    assert graph.stat().st_size <= scan._GRAPH_SIZE_CAP_BYTES
    assert classify(graph) == KIND_GRAPH
