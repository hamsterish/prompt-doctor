import json
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from prompt_doctor.ci import (
    CiError,
    CiFinding,
    CiReport,
    build_judge_factory,
    format_github,
    format_text,
    resolve_changed_files,
    resolve_target_models,
    run_ci,
)
from tests.conftest import make_settings

PACK = {"pack_id": "test", "rules": []}


class FakeJudge:
    def __init__(self, *, model="fake", findings=None, sleep=0.0, raises=None):
        self.model = model
        self.control = None
        self._findings = findings if findings is not None else []
        self._sleep = sleep
        self._raises = raises

    def complete_tool(self, *, system, user, tool):
        if self._sleep:
            time.sleep(self._sleep)
        if self._raises:
            raise self._raises
        return {"scores": {}, "findings": self._findings}


def _finding(rule_id="rule/x", severity="high", models=("sonnet-5",), old_text="", title="t", why="w"):
    return {
        "rule_id": rule_id,
        "models": list(models),
        "axis": "efficiency",
        "severity": severity,
        "title": title,
        "why": why,
        "old_text": old_text,
        "new_text": "",
    }


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    return repo


# --- resolve_changed_files ---------------------------------------------------


def test_resolve_changed_files_uses_explicit_list_and_dedupes():
    files = resolve_changed_files(
        base_ref=None, head_ref=None, changed_files=["a.md", "b.md", "a.md", " "]
    )
    assert files == ["a.md", "b.md"]


def test_resolve_changed_files_requires_base_ref_or_changed_file():
    with pytest.raises(CiError, match="base-ref"):
        resolve_changed_files(base_ref=None, head_ref=None, changed_files=None)


def test_resolve_changed_files_from_git_diff(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "a.md").write_text("one\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "branch", "-q", "base")
    (repo / "a.md").write_text("two\n")
    (repo / "b.md").write_text("new\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "change")

    files = resolve_changed_files(base_ref="base", head_ref="HEAD", changed_files=None, cwd=str(repo))
    assert set(files) == {"a.md", "b.md"}


def test_resolve_changed_files_git_failure_is_ci_error(tmp_path: Path):
    repo = _git_repo(tmp_path)
    with pytest.raises(CiError, match="git diff failed"):
        resolve_changed_files(base_ref="nonexistent-ref", head_ref="HEAD", changed_files=None, cwd=str(repo))


# --- resolve_target_models ----------------------------------------------------


def test_resolve_target_models_defaults_to_settings(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.models.enabled = ["sonnet-5"]
    assert resolve_target_models(None, settings=settings) == ["sonnet-5"]
    assert resolve_target_models([], settings=settings) == ["sonnet-5"]


def test_resolve_target_models_resolves_platform_ids(tmp_path: Path):
    settings = make_settings(tmp_path)
    resolved = resolve_target_models(["claude-sonnet-4-5", "opus-5"], settings=settings)
    assert resolved == ["sonnet-5", "opus-5"]


def test_resolve_target_models_unknown_raises(tmp_path: Path):
    settings = make_settings(tmp_path)
    with pytest.raises(ValueError, match="unknown target model"):
        resolve_target_models(["gpt-9"], settings=settings)


# --- run_ci: exit codes -------------------------------------------------------


def test_run_ci_clean_exit_zero(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(findings=[]),
    )
    assert report.exit_code == 0
    assert report.findings == []
    assert report.scanned_files == ["CLAUDE.md"]


def test_run_ci_high_finding_exits_two(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(findings=[_finding(severity="high", old_text="hello there")]),
    )
    assert report.exit_code == 2
    assert len(report.findings) == 1
    assert report.findings[0].severity == "high"


def test_run_ci_fail_on_never_never_exits_two(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        fail_on="never",
        judge_factory=lambda: FakeJudge(findings=[_finding(severity="high", old_text="hello there")]),
    )
    assert report.exit_code == 0


def test_run_ci_medium_below_high_fail_on_does_not_exit_two(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        fail_on="high",
        judge_factory=lambda: FakeJudge(findings=[_finding(severity="medium", old_text="hello there")]),
    )
    assert report.exit_code == 0
    assert len(report.findings) == 1


def test_run_ci_bad_target_model_is_operational_error(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        target_models=["gpt-9"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(),
    )
    assert report.exit_code == 1
    assert any("unknown target model" in e for e in report.errors)


def test_run_ci_no_base_ref_or_changed_file_is_operational_error(tmp_path: Path):
    settings = make_settings(tmp_path)
    report = run_ci(settings, pack=PACK, cwd=str(tmp_path), judge_factory=lambda: FakeJudge())
    assert report.exit_code == 1
    assert report.errors


def test_run_ci_judge_error_is_operational_error(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(raises=RuntimeError("judge unreachable")),
    )
    assert report.exit_code == 1
    assert any("judge unreachable" in e for e in report.errors)


# --- exit-code precedence: a finding at/above --fail-on beats a per-file
# operational error, so one flaky file never hides a real regression -------


def test_run_ci_error_on_one_file_and_high_finding_on_another_exits_two(tmp_path: Path):
    (tmp_path / "err.mdc").write_text("this one blows up\n")
    (tmp_path / "ok.mdc").write_text("clean high finding text\n")
    settings = make_settings(tmp_path)

    class SelectiveJudge:
        model = "fake"
        control = None

        def complete_tool(self, *, system, user, tool):
            if "err.mdc" in user:
                raise RuntimeError("judge unreachable")
            return {
                "scores": {},
                "findings": [_finding(severity="high", old_text="clean high finding text")],
            }

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["err.mdc", "ok.mdc"],
        cwd=str(tmp_path),
        judge_factory=SelectiveJudge,
    )
    assert report.exit_code == 2
    assert any(f.severity == "high" for f in report.findings)
    assert any("err.mdc" in e for e in report.errors)
    # partial failure must not be invisible just because a finding won
    assert any("err.mdc" in w for w in report.warnings)


def test_run_ci_errors_only_no_findings_exits_one(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(raises=RuntimeError("judge unreachable")),
    )
    assert report.exit_code == 1
    assert report.findings == []


def test_run_ci_findings_only_no_errors_exits_two(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(findings=[_finding(severity="high", old_text="hello there")]),
    )
    assert report.exit_code == 2
    assert report.errors == []


def test_run_ci_no_findings_no_errors_exits_zero(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(findings=[]),
    )
    assert report.exit_code == 0
    assert report.findings == []
    assert report.errors == []


def test_run_ci_fail_on_never_with_error_still_exits_one(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        fail_on="never",
        judge_factory=lambda: FakeJudge(raises=RuntimeError("judge unreachable")),
    )
    assert report.exit_code == 1
    assert any("judge unreachable" in e for e in report.errors)


def test_run_ci_json_report_still_carries_errors_when_partial(tmp_path: Path):
    (tmp_path / "err.mdc").write_text("this one blows up\n")
    (tmp_path / "ok.mdc").write_text("clean high finding text\n")
    settings = make_settings(tmp_path)

    class SelectiveJudge:
        model = "fake"
        control = None

        def complete_tool(self, *, system, user, tool):
            if "err.mdc" in user:
                raise RuntimeError("judge unreachable")
            return {
                "scores": {},
                "findings": [_finding(severity="high", old_text="clean high finding text")],
            }

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["err.mdc", "ok.mdc"],
        cwd=str(tmp_path),
        judge_factory=SelectiveJudge,
    )
    data = report.to_json_dict()
    assert any("err.mdc" in e for e in data["errors"])


# --- build_judge_factory: an exhausted budget must not start a judge call ---


def test_build_judge_factory_raises_on_exhausted_budget(tmp_path: Path, monkeypatch):
    settings = make_settings(tmp_path)
    judge_ctor = Mock(side_effect=AssertionError("Judge must not be constructed"))
    monkeypatch.setattr("prompt_doctor.ci.Judge", judge_ctor)
    factory = build_judge_factory(settings, remaining_s=lambda: 0)
    with pytest.raises(CiError, match="timeout budget exhausted"):
        factory()
    judge_ctor.assert_not_called()


def test_build_judge_factory_raises_on_negative_budget(tmp_path: Path, monkeypatch):
    settings = make_settings(tmp_path)
    judge_ctor = Mock(side_effect=AssertionError("Judge must not be constructed"))
    monkeypatch.setattr("prompt_doctor.ci.Judge", judge_ctor)
    factory = build_judge_factory(settings, remaining_s=lambda: -3.5)
    with pytest.raises(CiError, match="timeout budget exhausted"):
        factory()
    judge_ctor.assert_not_called()


def test_run_ci_exhausted_budget_before_any_work_is_operational_error(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    factory = build_judge_factory(settings, remaining_s=lambda: 0)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=factory,
    )
    assert report.exit_code == 1
    assert report.findings == []
    assert any("timeout budget exhausted" in e for e in report.errors)


# --- deterministic-only: zero LLM calls --------------------------------------


def test_deterministic_only_never_constructs_judge(tmp_path: Path):
    repeated = "This exact paragraph is repeated in the file on purpose to trigger the duplicate-instruction check."
    text = f"{repeated}\n\nsome other filler line\n\n{repeated}\n"
    (tmp_path / "CLAUDE.md").write_text(text)
    settings = make_settings(tmp_path)
    judge_factory = Mock(side_effect=AssertionError("judge must not be constructed"))

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
        fail_on="medium",
        judge_factory=judge_factory,
    )

    judge_factory.assert_not_called()
    assert report.exit_code == 2
    assert any(f.rule_id == "house/repeated-instructions" for f in report.findings)


def test_deterministic_only_true_ignores_missing_judge_factory(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
        judge_factory=None,
    )
    assert report.exit_code == 0
    assert report.errors == []


# --- max-files ----------------------------------------------------------------


def test_max_files_warns_and_scans_only_first_n(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("file 0\n")
    (tmp_path / "AGENTS.md").write_text("file 1\n")
    (tmp_path / ".cursorrules").write_text("file 2\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md", "AGENTS.md", ".cursorrules"],
        cwd=str(tmp_path),
        max_files=2,
        deterministic_only=True,
    )
    assert len(report.scanned_files) == 2
    assert report.scanned_files == ["CLAUDE.md", "AGENTS.md"]
    assert any("scanning only the first 2" in w for w in report.warnings)


# --- non-prompt-bearing files are silently ignored ---------------------------


def test_non_prompt_files_are_silently_ignored(tmp_path: Path):
    (tmp_path / "main.py").write_text("print('hi')\n")
    (tmp_path / "data.json").write_text(json.dumps({"a": 1}))
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["main.py", "data.json"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )
    assert report.scanned_files == []
    assert report.findings == []
    assert report.warnings == []
    assert report.exit_code == 0


# --- graph JSON extraction end to end ----------------------------------------

_GRAPH_FIXTURE = {
    "graphId": "g1",
    "name": "pr-summary",
    "nodes": [
        {
            "id": "n0",
            "instanceConfiguration": {
                "model": "sonnet",
                "prompt": "Summarise the diff for {{repo}} PR {{prNumber}}. Keep it under 150 words.",
                "systemPrompt": {"name": "shared-system-prompt", "version": 3},
            },
        }
    ],
}


def test_run_ci_extracts_graph_prompt_and_tags_json_path(tmp_path: Path):
    graph_path = tmp_path / "pr-summary.json"
    graph_path.write_text(json.dumps(_GRAPH_FIXTURE))
    settings = make_settings(tmp_path)
    quote = "Summarise the diff"

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["pr-summary.json"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(findings=[_finding(severity="medium", old_text=quote)]),
    )

    assert report.scanned_files == ["pr-summary.json"]
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.json_path == "nodes[0].instanceConfiguration.prompt"
    # object-valued systemPrompt (a reference, not inline text) must never be extracted/scored.
    assert all(f.json_path != "nodes[0].instanceConfiguration.systemPrompt" for f in report.findings)


def test_non_graph_json_is_not_scanned(tmp_path: Path):
    (tmp_path / "config.json").write_text(json.dumps({"a": 1, "b": [1, 2, 3]}))
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["config.json"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )
    assert report.scanned_files == []


# --- graph findings cite the node's real physical JSON line, not line 1 -----
# Regression coverage for a line-number bug: file_text(unit)
# returned the raw JSON, but a graph unit's old_text quote is matched against
# the DECODED prompt string, so it never matched inside JSON-escaped text and
# silently fell back to line=1. These fixtures are literal JSON text (not
# json.dumps output) so the expected physical line is visible by inspection
# and asserted as an exact number, per node.

_REPEATED_PARAGRAPH = (
    "This exact paragraph is repeated in the file on purpose to trigger the "
    "duplicate-instruction check."
)

# node0's "prompt" key sits on line 8; the value's own \n\n escapes stay
# JSON-escaped literal backslash-n's on that one physical line (a JSON string
# can't contain a literal newline), so the dup lives on line 8 too.
_GRAPH_SINGLE_NODE_JSON = (
    "{\n"
    '  "graphId": "g-single",\n'
    '  "nodes": [\n'
    "    {\n"
    '      "id": "n0",\n'
    '      "instanceConfiguration": {\n'
    '        "model": "sonnet",\n'
    f'        "prompt": "{_REPEATED_PARAGRAPH}\\n\\nsome filler between the two copies\\n\\n{_REPEATED_PARAGRAPH}"\n'
    "      }\n"
    "    }\n"
    "  ]\n"
    "}\n"
)

# node0's "prompt" key sits on line 8 (no duplicate there); node1's sits on
# line 15 and is where the duplicate-instruction finding must land.
_GRAPH_TWO_NODE_JSON = (
    "{\n"
    '  "graphId": "g-two",\n'
    '  "nodes": [\n'
    "    {\n"
    '      "id": "n0",\n'
    '      "instanceConfiguration": {\n'
    '        "model": "sonnet",\n'
    '        "prompt": "unrelated first node prompt with nothing duplicated"\n'
    "      }\n"
    "    },\n"
    "    {\n"
    '      "id": "n1",\n'
    '      "instanceConfiguration": {\n'
    '        "model": "sonnet",\n'
    f'        "prompt": "{_REPEATED_PARAGRAPH}\\n\\nsome other filler line in between\\n\\n{_REPEATED_PARAGRAPH}"\n'
    "      }\n"
    "    }\n"
    "  ]\n"
    "}\n"
)


def test_graph_finding_line_is_the_nodes_real_json_line_not_one(tmp_path: Path):
    graph_path = tmp_path / "dup.json"
    graph_path.write_text(_GRAPH_SINGLE_NODE_JSON)
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["dup.json"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )

    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.rule_id == "house/repeated-instructions"
    assert finding.json_path == "nodes[0].instanceConfiguration.prompt"
    assert finding.line == 8
    assert finding.line != 1


def test_graph_finding_in_second_node_points_at_second_nodes_line(tmp_path: Path):
    graph_path = tmp_path / "dup-two.json"
    graph_path.write_text(_GRAPH_TWO_NODE_JSON)
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["dup-two.json"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )

    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.json_path == "nodes[1].instanceConfiguration.prompt"
    # A naive fix (return unit.text and line-index into
    # it) would land on a line inside the DECODED prompt string, not a real
    # line of dup-two.json — this asserts the real, file-relative line of
    # node 1, distinct from node 0's line (8), catching that regression.
    assert finding.line == 15
    assert finding.line != 8
    assert finding.line != 1


def test_non_graph_finding_still_uses_per_quote_line_lookup(tmp_path: Path):
    text = "line one\nline two\nTHE QUOTE IS HERE on this line\nline four\n"
    (tmp_path / "CLAUDE.md").write_text(text)
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(
            findings=[_finding(old_text="THE QUOTE IS HERE", rule_id="house/x")]
        ),
    )

    assert len(report.findings) == 1
    assert report.findings[0].line == 3


def test_graph_finding_line_carried_by_github_and_json_formats(tmp_path: Path):
    graph_path = tmp_path / "dup.json"
    graph_path.write_text(_GRAPH_SINGLE_NODE_JSON)
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["dup.json"],
        cwd=str(tmp_path),
        deterministic_only=True,
        fail_on="medium",
    )

    assert report.findings[0].line == 8

    gh_lines = format_github(report, fail_on="medium")
    assert len(gh_lines) == 1
    assert gh_lines[0].startswith("::error file=dup.json,line=8::house/repeated-instructions")

    data = report.to_json_dict()
    assert data["findings"][0]["line"] == 8


# --- output ordering stability -------------------------------------------------


def test_findings_sorted_by_path_then_rule_id(tmp_path: Path):
    (tmp_path / "b.mdc").write_text("bbb text here\n")
    (tmp_path / "a.mdc").write_text("aaa text here\n")
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["a.mdc", "b.mdc"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(
            findings=[
                _finding(rule_id="zzz/rule", severity="low", old_text="aaa text here"),
                _finding(rule_id="aaa/rule", severity="low", old_text="bbb text here"),
            ]
        ),
    )
    paths_and_rules = [(f.path, f.rule_id) for f in report.findings]
    assert paths_and_rules == sorted(paths_and_rules)


# --- concurrency: each worker gets its own Judge -----------------------------


def test_jobs_concurrency_each_call_gets_fresh_judge(tmp_path: Path):
    for i in range(4):
        (tmp_path / f"f{i}.mdc").write_text(f"content number {i} here\n")
    settings = make_settings(tmp_path)
    seen: list[FakeJudge] = []

    def factory():
        judge = FakeJudge()
        seen.append(judge)
        return judge

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=[f"f{i}.mdc" for i in range(4)],
        cwd=str(tmp_path),
        jobs=4,
        judge_factory=factory,
    )
    assert report.exit_code == 0
    assert len(seen) == 4
    assert len({id(j) for j in seen}) == 4


# --- timeout ------------------------------------------------------------------


def test_timeout_exceeded_reports_partial_and_exits_one(tmp_path: Path):
    (tmp_path / "a.mdc").write_text("aaa\n")
    (tmp_path / "b.mdc").write_text("bbb\n")
    settings = make_settings(tmp_path)

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["a.mdc", "b.mdc"],
        cwd=str(tmp_path),
        jobs=2,
        timeout_s=0.05,
        judge_factory=lambda: FakeJudge(sleep=1.0),
    )
    assert report.exit_code == 1
    assert any("timeout" in e.lower() for e in report.errors)


class FakeCliJudge:
    """Stand-in for a claude-cli-backend Judge that never touches the real
    `claude` binary or the network: it starts a real, harmless child
    process (`sleep`) so `Judge.control`'s attach/detach protocol and
    `_kill_process` (ci.py's `_KillSwitch` calls straight into it) run for
    real, and blocks the calling thread in `Popen.wait()` the same way
    `_complete_cli`'s `communicate()` blocks on a live judge call.
    """

    def __init__(self, *, hold_s: float = 6.0):
        self.control = None
        self.model = "fake-cli"
        self.proc: subprocess.Popen | None = None
        self._hold_s = hold_s

    def complete_tool(self, *, system, user, tool):
        proc = subprocess.Popen(["sleep", str(self._hold_s)], start_new_session=True)
        self.proc = proc
        if self.control is not None:
            self.control.attach(proc)
        try:
            proc.wait()
        finally:
            if self.control is not None:
                self.control.detach(proc)
        if proc.returncode is not None and proc.returncode < 0:
            from prompt_doctor.llm import JudgeStopped

            raise JudgeStopped("audit stopped")
        return {"scores": {}, "findings": []}


def test_timeout_kills_inflight_judge_subprocess(tmp_path: Path):
    (tmp_path / "a.mdc").write_text("aaa text here\n")
    settings = make_settings(tmp_path)
    created: list[FakeCliJudge] = []

    def factory():
        judge = FakeCliJudge(hold_s=6.0)
        created.append(judge)  # strong ref: must survive past run_ci returning
        return judge

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["a.mdc"],
        cwd=str(tmp_path),
        jobs=1,
        timeout_s=0.2,
        judge_factory=factory,
    )

    assert report.exit_code == 1
    assert len(created) == 1
    proc = created[0].proc
    assert proc is not None
    assert proc.returncode is not None  # the subprocess actually exited
    assert proc.returncode < 0  # died to a signal, not a clean 0 exit
    assert any("killed in-flight" in e and "a.mdc" in e for e in report.errors)


def test_timeout_returns_promptly_not_after_full_worker_duration(tmp_path: Path):
    (tmp_path / "a.mdc").write_text("aaa text here\n")
    (tmp_path / "b.mdc").write_text("bbb text here\n")
    settings = make_settings(tmp_path)
    created: list[FakeCliJudge] = []

    def factory():
        judge = FakeCliJudge(hold_s=6.0)
        created.append(judge)
        return judge

    started = time.monotonic()
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["a.mdc", "b.mdc"],
        cwd=str(tmp_path),
        jobs=2,
        timeout_s=0.2,
        judge_factory=factory,
    )
    elapsed = time.monotonic() - started

    assert report.exit_code == 1
    assert len(created) == 2
    # Bounded by the kill path, not by the 6s a wedged worker would hold the
    # pool open for — generous margin over --timeout-s and kill overhead,
    # nowhere near the 6s this asserts we did NOT block for.
    assert elapsed < 3.0


def test_timeout_message_distinguishes_cancelled_from_killed(tmp_path: Path):
    (tmp_path / "a.mdc").write_text("aaa text here\n")
    (tmp_path / "b.mdc").write_text("bbb text here\n")
    settings = make_settings(tmp_path)
    created: list[FakeCliJudge] = []

    def factory():
        judge = FakeCliJudge(hold_s=6.0)
        created.append(judge)
        return judge

    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["a.mdc", "b.mdc"],
        cwd=str(tmp_path),
        jobs=1,  # a single worker: the second file never starts at all
        timeout_s=0.3,
        judge_factory=factory,
    )

    assert report.exit_code == 1
    # Only the file that actually got to run ever got a Judge constructed —
    # the queued one was cancelled before `judge_factory` was ever called.
    assert len(created) == 1
    message = "; ".join(report.errors)
    assert "a.mdc" in message
    assert "b.mdc" in message
    assert "killed in-flight" in message
    assert "cancelled" in message and "never started" in message


# --- build_judge_factory: clamps to remaining budget -------------------------


def test_build_judge_factory_clamps_timeout_to_remaining_budget(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.judge.backend = "claude-cli"
    settings.judge.timeout_s = 300
    factory = build_judge_factory(settings, remaining_s=lambda: 5)
    judge = factory()
    assert judge.timeout_s == 5


def test_build_judge_factory_effort_override(tmp_path: Path):
    settings = make_settings(tmp_path)
    factory = build_judge_factory(settings, effort="low")
    judge = factory()
    assert judge.effort == "low"


# --- formatting ---------------------------------------------------------------


def test_format_text_and_github_and_json_shapes(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(
            findings=[_finding(severity="high", old_text="hello there", rule_id="house/x")]
        ),
    )

    text_lines = format_text(report)
    assert any("house/x" in line for line in text_lines)

    gh_lines = format_github(report, fail_on="high")
    assert gh_lines[0].startswith("::error file=CLAUDE.md,line=1::house/x")

    gh_warn = format_github(report, fail_on="never")
    assert gh_warn[0].startswith("::warning ")

    data = report.to_json_dict()
    assert data["version"] == 1
    assert data["summary"]["scanned"] == 1
    assert data["summary"]["bySeverity"]["high"] == 1
    assert data["findings"][0]["rule"] == "house/x"
    assert "jsonPath" not in data["findings"][0]


# --- format_github workflow-command escaping ---------------------------------
# The judge's `why` is freeform LLM text: a real newline, `\r`, or `%` in it
# must not corrupt the `::error`/`::warning` line into two annotations (or
# split its property list). Built directly from CiReport/CiFinding — no
# judge involved, so there's nothing to mock.


def _report(findings: list[CiFinding]) -> CiReport:
    return CiReport(target_models=["sonnet-5"], scanned_files=["x"], findings=findings)


def test_newline_in_message_stays_one_annotation_line():
    finding = CiFinding(
        path="CLAUDE.md",
        rule_id="house/x",
        severity="high",
        message="first line\nsecond line",
        model="sonnet-5",
    )
    lines = format_github(_report([finding]), fail_on="high")
    assert len(lines) == 1
    assert "\n" not in lines[0]
    assert "%0A" in lines[0]


def test_percent_escaped_before_newline_replacement_not_double_escaped():
    finding = CiFinding(
        path="CLAUDE.md",
        rule_id="house/x",
        severity="high",
        message="uses 100% of budget\nsecond line",
        model="sonnet-5",
    )
    lines = format_github(_report([finding]), fail_on="high")
    assert len(lines) == 1
    assert "100%25 of budget%0Asecond line" in lines[0]
    # Escaping newline first would turn the `%` in `%0A` into `%2525...`.
    assert "%2525" not in lines[0]


def test_crlf_in_message_becomes_percent_0d_0a():
    finding = CiFinding(
        path="CLAUDE.md",
        rule_id="house/x",
        severity="high",
        message="before\r\nafter",
        model="sonnet-5",
    )
    lines = format_github(_report([finding]), fail_on="high")
    assert len(lines) == 1
    assert "before%0D%0Aafter" in lines[0]


def test_comma_and_colon_in_path_do_not_split_property_list():
    finding = CiFinding(
        path="notes,dir/a:b.md",
        rule_id="house/x",
        severity="high",
        message="plain message",
        model="sonnet-5",
        line=3,
    )
    lines = format_github(_report([finding]), fail_on="high")
    assert len(lines) == 1
    assert lines[0].startswith("::error file=notes%2Cdir/a%3Ab.md,line=3::house/x plain message")


def test_plain_message_annotation_is_byte_for_byte_unchanged():
    finding = CiFinding(
        path="CLAUDE.md",
        rule_id="house/x",
        severity="high",
        message="ordinary text, nothing special",
        model="sonnet-5",
        line=1,
    )
    lines = format_github(_report([finding]), fail_on="high")
    assert lines == ["::error file=CLAUDE.md,line=1::house/x ordinary text, nothing special"]


# --- regression: every kind classify() recognises must be scanned, not just
# KIND_PROMPT/KIND_GRAPH, and must carry its real kind into rule filtering ---


def test_changed_skill_md_is_scanned_not_dropped(tmp_path: Path):
    skill_dir = tmp_path / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("skill body\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["skills/demo/SKILL.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )
    assert len(report.scanned_files) >= 1
    assert "skills/demo/SKILL.md" in report.scanned_files


def test_changed_memory_and_lesson_files_are_scanned(tmp_path: Path):
    memory_path = tmp_path / "proj" / "memory" / "MEMORY.md"
    memory_path.parent.mkdir(parents=True)
    memory_path.write_text("memory body\n")
    lesson_path = tmp_path / "lessons" / "dns.md"
    lesson_path.parent.mkdir(parents=True)
    lesson_path.write_text("lesson body\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["proj/memory/MEMORY.md", "lessons/dns.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )
    assert set(report.scanned_files) == {"proj/memory/MEMORY.md", "lessons/dns.md"}


def test_rule_kind_uses_real_classify_kind_not_hardcoded_prompt(tmp_path: Path):
    from prompt_doctor.ingest import merge_pack
    from prompt_doctor.ruleset import load_house_rules, load_seed_pack

    pack = merge_pack(
        vendor_rules=load_seed_pack()["rules"],
        house_rules=load_house_rules(),
        pack_id="test",
        sources=[],
    )
    skill_dir = tmp_path / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("as of 2024-01-01 this cluster has 5 nodes\n")
    (tmp_path / "CLAUDE.md").write_text("voice notes\n")
    settings = make_settings(tmp_path)
    captured: list[tuple[str, str]] = []

    class RecordingJudge:
        model = "fake"
        control = None

        def complete_tool(self, *, system, user, tool):
            captured.append((user, system))
            return {"scores": {}, "findings": []}

    run_ci(
        settings,
        pack=pack,
        changed_files=["skills/demo/SKILL.md", "CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=RecordingJudge,
    )

    by_name = {}
    for user, system in captured:
        for line in user.splitlines():
            if line.startswith("name: "):
                by_name[line.removeprefix("name: ")] = system
                break

    assert set(by_name) == {"skills/demo/SKILL.md", "CLAUDE.md"}
    # house/skills-evergreen is scoped to kind "skill" only — it must show up
    # for the SKILL.md unit and must NOT show up for the CLAUDE.md unit. If ci
    # hardcoded rule_kind="prompt" for the SKILL.md unit, this rule would be
    # missing from the SKILL.md system prompt entirely.
    assert "house/skills-evergreen" in by_name["skills/demo/SKILL.md"]
    assert "house/skills-evergreen" not in by_name["CLAUDE.md"]


def test_graph_extracted_unit_uses_prompt_rule_kind(tmp_path: Path):
    # No rule in house.yaml/seed.yaml is scoped to kind "graph" — the
    # extracted text must be audited as kind "prompt" or it gets zero rules.
    from prompt_doctor.ingest import merge_pack
    from prompt_doctor.ruleset import load_house_rules, load_seed_pack

    pack = merge_pack(
        vendor_rules=load_seed_pack()["rules"],
        house_rules=load_house_rules(),
        pack_id="test",
        sources=[],
    )
    graph_path = tmp_path / "pr-summary.json"
    graph_path.write_text(json.dumps(_GRAPH_FIXTURE))
    settings = make_settings(tmp_path)
    captured: list[str] = []

    class RecordingJudge:
        model = "fake"
        control = None

        def complete_tool(self, *, system, user, tool):
            captured.append(system)
            return {"scores": {}, "findings": []}

    run_ci(
        settings,
        pack=pack,
        changed_files=["pr-summary.json"],
        cwd=str(tmp_path),
        judge_factory=RecordingJudge,
    )
    assert len(captured) == 1
    system = captured[0]
    # A prompt-scoped rule must be present (proves kind="prompt" was applied)…
    assert "house/repeated-instructions" in system
    # …and a skill-only rule must be absent (proves it was NOT mistakenly
    # scored as kind="skill", and — since no rule is scoped to "graph" at
    # all — that it wasn't left with an empty, kind="graph" rule set either).
    assert "house/skills-evergreen" not in system


# --- --include-kind -----------------------------------------------------------


def test_include_kind_filters_to_requested_kinds(tmp_path: Path):
    skill_dir = tmp_path / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("skill body\n")
    (tmp_path / "CLAUDE.md").write_text("prompt body\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["skills/demo/SKILL.md", "CLAUDE.md"],
        cwd=str(tmp_path),
        include_kinds=["skill"],
        deterministic_only=True,
    )
    assert report.scanned_files == ["skills/demo/SKILL.md"]


def test_include_kind_unknown_is_operational_error(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("x\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        include_kinds=["widget"],
        deterministic_only=True,
    )
    assert report.exit_code == 1
    assert any("unknown --include-kind" in e for e in report.errors)


# --- explicit --changed-file vs --base-ref auto-discovery asymmetry ---------


def test_explicit_changed_file_treats_unrecognized_md_as_prompt(tmp_path: Path):
    core_dir = tmp_path / "core"
    core_dir.mkdir()
    (core_dir / "foo.md").write_text("extra prompt content\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["core/foo.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
    )
    assert report.scanned_files == ["core/foo.md"]


def test_base_ref_auto_discovery_stays_classify_only(tmp_path: Path):
    repo = _git_repo(tmp_path)
    _git(repo, "commit", "--allow-empty", "-q", "-m", "base")
    _git(repo, "branch", "-q", "base")
    core_dir = repo / "core"
    core_dir.mkdir()
    (core_dir / "foo.md").write_text("extra prompt content\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "add foo")
    settings = make_settings(repo)
    report = run_ci(
        settings,
        pack=PACK,
        base_ref="base",
        head_ref="HEAD",
        cwd=str(repo),
        deterministic_only=True,
    )
    assert report.scanned_files == []


# --- model-independent findings emit once, not once per target model -------


def test_deterministic_finding_collapses_to_all_models(tmp_path: Path):
    repeated = "This exact paragraph is repeated in the file on purpose to trigger the duplicate-instruction check."
    (tmp_path / "CLAUDE.md").write_text(f"{repeated}\n\nfiller\n\n{repeated}\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        deterministic_only=True,
        fail_on="medium",
    )
    dup_findings = [f for f in report.findings if f.rule_id == "house/repeated-instructions"]
    assert len(dup_findings) == 1
    assert dup_findings[0].model == "all"


def test_deterministic_finding_keeps_real_model_name_for_single_target(tmp_path: Path):
    repeated = "This exact paragraph is repeated in the file on purpose to trigger the duplicate-instruction check."
    (tmp_path / "CLAUDE.md").write_text(f"{repeated}\n\nfiller\n\n{repeated}\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        target_models=["sonnet-5"],
        cwd=str(tmp_path),
        deterministic_only=True,
        fail_on="medium",
    )
    dup_findings = [f for f in report.findings if f.rule_id == "house/repeated-instructions"]
    assert len(dup_findings) == 1
    assert dup_findings[0].model == "sonnet-5"


def test_model_specific_finding_does_not_collapse(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(
            findings=[_finding(models=("opus-5",), old_text="hello there")]
        ),
    )
    assert len(report.findings) == 1
    assert report.findings[0].model == "opus-5"


def test_llm_finding_covering_all_models_also_collapses(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("hello there\n")
    settings = make_settings(tmp_path)
    all_models = ["fable-5", "opus-5", "sonnet-5", "grok-4.6", "haiku-4.5"]
    report = run_ci(
        settings,
        pack=PACK,
        changed_files=["CLAUDE.md"],
        cwd=str(tmp_path),
        judge_factory=lambda: FakeJudge(
            findings=[_finding(models=all_models, old_text="hello there")]
        ),
    )
    assert len(report.findings) == 1
    assert report.findings[0].model == "all"
