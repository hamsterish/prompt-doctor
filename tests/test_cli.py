import json

import yaml
from typer.testing import CliRunner

from prompt_doctor.cli import app
from prompt_doctor.config import load_settings
from tests.conftest import make_settings

runner = CliRunner()


def _cli_env(tmp_path, monkeypatch, **bench):
    settings = make_settings(tmp_path)
    payload = {
        "data_dir": settings.data_dir,
        "scan": {
            "spots": [
                {
                    "path": str(tmp_path),
                    "kinds": ["skill", "prompt", "memory", "lesson"],
                }
            ]
        },
        "bench": {
            "cwd": str(tmp_path),
            "repeats": 1,
            "topics": [{"id": "t1", "title": "One", "prompt": "hello there"}],
            **bench,
        },
    }
    path = settings.config_file_path()
    path.write_text(yaml.safe_dump(payload))
    monkeypatch.setenv("PROMPT_DOCTOR_CONFIG", str(path))
    return path


def test_bench_show_empty(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    result = runner.invoke(app, ["bench", "--show"])
    assert result.exit_code == 0, result.output
    assert "project" in result.stdout
    assert "before   not yet" in result.stdout
    assert "no completed runs" in result.stdout
    assert "cwd" not in result.stdout.lower()


def test_bench_show_saves_cwd_and_repeats(tmp_path, monkeypatch):
    path = _cli_env(tmp_path, monkeypatch)
    nested = tmp_path / "proj"
    nested.mkdir()
    result = runner.invoke(
        app, ["bench", "--cwd", str(nested), "--repeats", "2", "--show"]
    )
    assert result.exit_code == 0, result.output
    saved = load_settings(path)
    assert saved.bench.cwd == str(nested.resolve())
    assert saved.bench.repeats == 2


def test_bench_rejects_unknown_arm(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    result = runner.invoke(app, ["bench", "--arm", "sideways"])
    assert result.exit_code == 1
    assert "baseline" in result.stderr


def test_help_lists_bench_topics_and_spots():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "bench" in result.stdout
    assert "topics" in result.stdout
    assert "spots" in result.stdout
    assert "scope" in result.stdout


def test_spots_list_add_kinds_remove(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    listed = runner.invoke(app, ["spots"])
    assert listed.exit_code == 0, listed.output
    assert str(tmp_path) in listed.stdout
    extra = tmp_path / "extra"
    extra.mkdir()
    added = runner.invoke(app, ["spots", "add", str(extra), "--kinds", "skill,memory"])
    assert added.exit_code == 0, added.output
    assert "skill,memory" in added.stdout.replace(" ", "")
    kinds = runner.invoke(app, ["spots", "kinds", str(extra), "none"])
    assert kinds.exit_code == 0, kinds.output
    assert "off" in kinds.stdout
    removed = runner.invoke(app, ["spots", "remove", str(extra)])
    assert removed.exit_code == 0, removed.output
    assert str(extra) not in removed.stdout
    missing = runner.invoke(app, ["spots", "remove", str(extra)])
    assert missing.exit_code == 1


def test_scope_add_and_clear(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    folder = tmp_path / "limit"
    folder.mkdir()
    added = runner.invoke(app, ["scope", "add", str(folder)])
    assert added.exit_code == 0, added.output
    assert str(folder.resolve()) in added.stdout
    cleared = runner.invoke(app, ["scope", "clear"])
    assert cleared.exit_code == 0, cleared.output
    assert "no limit" in cleared.stdout


def test_ci_deterministic_only_clean_exits_zero(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    result = runner.invoke(
        app, ["ci", "--changed-file", "CLAUDE.md", "--deterministic-only"]
    )
    assert result.exit_code == 0, result.output
    assert "scanned 1 file" in result.stdout


def test_ci_deterministic_only_finding_exits_two_with_medium_fail_on(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    repeated = "This exact paragraph is repeated in the file on purpose to trigger the duplicate-instruction check."
    (tmp_path / "CLAUDE.md").write_text(f"{repeated}\n\nfiller\n\n{repeated}\n")
    result = runner.invoke(
        app,
        ["ci", "--changed-file", "CLAUDE.md", "--deterministic-only", "--fail-on", "medium"],
    )
    assert result.exit_code == 2, result.output
    assert "house/repeated-instructions" in result.stdout


def test_ci_format_json_shape(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    result = runner.invoke(
        app, ["ci", "--changed-file", "CLAUDE.md", "--deterministic-only", "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["version"] == 1
    assert data["files"] == ["CLAUDE.md"]
    assert data["summary"]["scanned"] == 1


def test_ci_rejects_unknown_fail_on(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["ci", "--changed-file", "x.md", "--fail-on", "sideways"])
    assert result.exit_code == 1
    assert "fail-on" in result.stderr


def test_ci_rejects_unknown_format(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["ci", "--changed-file", "x.md", "--format", "xml"])
    assert result.exit_code == 1
    assert "format" in result.stderr


def test_ci_no_base_ref_or_changed_file_exits_one(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["ci", "--deterministic-only"])
    assert result.exit_code == 1
    assert "base-ref" in result.stderr


def test_ci_target_model_resolution_and_github_format(tmp_path, monkeypatch):
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "CLAUDE.md").write_text("hello there\n")

    class FakeJudge:
        model = "fake"
        control = None

        def complete_tool(self, *, system, user, tool):
            return {
                "scores": {},
                "findings": [
                    {
                        "rule_id": "house/x",
                        "models": ["sonnet-5"],
                        "axis": "efficiency",
                        "severity": "high",
                        "title": "t",
                        "why": "w",
                        "old_text": "hello there",
                        "new_text": "",
                    }
                ],
            }

    import prompt_doctor.ci as ci_module

    monkeypatch.setattr(ci_module, "build_judge_factory", lambda *a, **k: FakeJudge)
    result = runner.invoke(
        app,
        [
            "ci",
            "--changed-file",
            "CLAUDE.md",
            "--target-model",
            "claude-sonnet-4-5",
            "--format",
            "github",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "::error file=CLAUDE.md,line=1::house/x" in result.stdout
