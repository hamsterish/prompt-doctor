from pathlib import Path

from prompt_doctor import service
from prompt_doctor.models import CATALOG_IDS
from tests.conftest import TEST_MODELS, make_settings


class FakeJudge:
    model = "fake"

    def complete_tool(self, *, system, user, tool):
        return {
            "scores": {
                "fable-5": {"efficiency": 80, "bug": 80},
                "opus-5": {"efficiency": 80, "bug": 80},
                "sonnet-5": {"efficiency": 80, "bug": 80},
                "grok-4.6": {"efficiency": 80, "bug": 80},
            },
            "findings": [],
        }


def test_scan_then_stats(tmp_path: Path):
    skill = tmp_path / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# demo\n")
    settings = make_settings(tmp_path, skills=[str(tmp_path / "skills")])
    result = service.upsert_scan(settings)
    assert result["count"] == 1
    assert result["kinds"]["skill"] == 1
    stats = service.stats(settings)
    assert stats["artifacts"]["skill"] == 1
    assert stats["pending"] == 0
    assert str(tmp_path / "skills") in stats["roots"]["skills"]
    assert stats["scan_paths"]
    assert stats["judge"]["worker"] == "sonnet"
    assert stats["judge"]["orchestrator"] == "opus"
    assert stats["models"]["enabled"] == TEST_MODELS
    assert [m["id"] for m in stats["models"]["catalog"]] == list(CATALOG_IDS)


def test_audit_emits_progress(tmp_path: Path):
    skill_a = tmp_path / "skills" / "one" / "SKILL.md"
    skill_b = tmp_path / "skills" / "two" / "SKILL.md"
    skill_a.parent.mkdir(parents=True)
    skill_b.parent.mkdir(parents=True)
    skill_a.write_text("# one\n")
    skill_b.write_text("# two\n")
    settings = make_settings(tmp_path, skills=[str(tmp_path / "skills")])
    service.upsert_scan(settings)
    events = []
    result = service.run_audit(settings, judge=FakeJudge(), on_progress=events.append)
    assert result["audited"] == 2
    assert events[0]["phase"] == "start"
    assert events[0]["total"] == 2
    scoring = [e for e in events if e.get("current")]
    assert {e["current"] for e in scoring} == {"one", "two"}
    assert events[-1]["phase"] == "done"
    assert events[-1]["done"] == 2
    assert events[-1]["remaining"] == 0
    scored = [e for e in events if e.get("phase") == "scored"]
    assert [e["last"]["name"] for e in scored] == ["one", "two"]
    assert events[-1]["last"]["name"] == "two"
    assert events[-1]["last"]["finding_count"] == 0


def test_audit_pauses_after_first(tmp_path: Path):
    skill_a = tmp_path / "skills" / "one" / "SKILL.md"
    skill_b = tmp_path / "skills" / "two" / "SKILL.md"
    skill_a.parent.mkdir(parents=True)
    skill_b.parent.mkdir(parents=True)
    skill_a.write_text("# one\n")
    skill_b.write_text("# two\n")
    settings = make_settings(tmp_path, skills=[str(tmp_path / "skills")])
    service.upsert_scan(settings)
    ctrl = service.JobControl()

    def on_progress(p):
        if p.get("phase") == "scored" and p.get("done") == 1:
            ctrl.request("pause")

    result = service.run_audit(
        settings, judge=FakeJudge(), control=ctrl, on_progress=on_progress
    )
    assert result["phase"] == "paused"
    assert result["audited"] == 1
    assert result["remaining"] == 1
    assert result["total"] == 2
    assert result["done"] == 1
    assert result["already"] == 0


def test_audit_resume_keeps_corpus_progress(tmp_path: Path):
    skills = tmp_path / "skills"
    for name in ("one", "two", "three"):
        path = skills / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"# {name}\n")
    settings = make_settings(tmp_path, skills=[str(skills)])
    service.upsert_scan(settings)
    ctrl = service.JobControl()

    def on_progress(p):
        if p.get("phase") == "scored" and p.get("done") == 1:
            ctrl.request("pause")

    paused = service.run_audit(
        settings, judge=FakeJudge(), control=ctrl, on_progress=on_progress
    )
    assert paused["phase"] == "paused"
    assert paused["done"] == 1
    assert paused["total"] == 3

    calls = []

    class CountingJudge(FakeJudge):
        def complete_tool(self, *, system, user, tool):
            calls.append(user)
            return super().complete_tool(system=system, user=user, tool=tool)

    events = []
    result = service.run_audit(
        settings, judge=CountingJudge(), resume=True, on_progress=events.append
    )
    assert events[0]["phase"] == "start"
    assert events[0]["done"] == 1
    assert events[0]["total"] == 3
    assert events[0]["already"] == 1
    assert events[0]["remaining"] == 2
    assert events[0]["kind_totals"]["skill"] == 3
    assert events[0]["remaining_kinds"]["skill"] == 2
    assert len(calls) == 2
    assert result["phase"] == "done"
    assert result["audited"] == 2
    assert result["done"] == 3
    assert result["total"] == 3
    assert result["remaining"] == 0


def test_clean_inbox_reaudits_everything_in_scope(tmp_path: Path):
    skills = tmp_path / "skills"
    path = skills / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("# demo\n")
    settings = make_settings(tmp_path, skills=[str(skills)])
    service.upsert_scan(settings)
    first = service.run_audit(settings, judge=FakeJudge())
    assert first["audited"] == 1
    path.write_text("# demo changed\n")
    again = service.run_audit(settings, judge=FakeJudge())
    assert again["audited"] == 1
    assert again["already"] == 0


def test_open_or_skipped_findings_hold_already_scored_files(tmp_path: Path):
    skills = tmp_path / "skills"
    path = skills / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("# demo\n")
    settings = make_settings(tmp_path, skills=[str(skills)])
    service.upsert_scan(settings)

    class FindingJudge(FakeJudge):
        def complete_tool(self, *, system, user, tool):
            payload = super().complete_tool(system=system, user=user, tool=tool)
            payload["findings"] = [
                {
                    "rule_id": "house/trim",
                    "models": ["sonnet-5"],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "trim",
                    "why": "x",
                    "old_text": "# demo\n",
                    "new_text": "# demo\n\n",
                }
            ]
            return payload

    first = service.run_audit(settings, judge=FindingJudge())
    assert first["finding_count"] == 1
    path.write_text("# demo changed\n")
    assert [item["name"] for item in service.artifacts_needing_audit(settings)] == []
    held = service.run_audit(settings, judge=FakeJudge())
    assert held["audited"] == 0
    assert held["already"] == 1

    from prompt_doctor.db import connect

    with connect(settings.db_path()) as conn:
        finding_id = conn.execute("SELECT id FROM findings").fetchone()["id"]
    service.skip(settings, finding_id)
    path.write_text("# demo skipped\n")
    assert service.artifacts_needing_audit(settings) == []

    forced = service.run_audit(settings, judge=FakeJudge(), force=True)
    assert forced["audited"] == 1


def test_applied_findings_do_not_hold_the_corpus(tmp_path: Path):
    skills = tmp_path / "skills"
    path = skills / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("# demo\n")
    settings = make_settings(tmp_path, skills=[str(skills)])
    service.upsert_scan(settings)

    class FindingJudge(FakeJudge):
        def complete_tool(self, *, system, user, tool):
            payload = super().complete_tool(system=system, user=user, tool=tool)
            payload["findings"] = [
                {
                    "rule_id": "house/trim",
                    "models": ["sonnet-5"],
                    "axis": "efficiency",
                    "severity": "low",
                    "title": "trim",
                    "why": "x",
                    "old_text": "# demo\n",
                    "new_text": "# demo\n\n",
                }
            ]
            return payload

    service.run_audit(settings, judge=FindingJudge())
    from prompt_doctor.db import connect

    with connect(settings.db_path()) as conn:
        finding_id = conn.execute("SELECT id FROM findings").fetchone()["id"]
    (settings.data_path() / "backups").mkdir(parents=True, exist_ok=True)
    service.apply(settings, finding_id)
    assert [item["name"] for item in service.artifacts_needing_audit(settings)] == ["demo"]
    again = service.run_audit(settings, judge=FakeJudge())
    assert again["audited"] == 1


def test_artifact_ids_rescores_one_dirty_file(tmp_path: Path):
    skills = tmp_path / "skills"
    one = skills / "one" / "SKILL.md"
    two = skills / "two" / "SKILL.md"
    one.parent.mkdir(parents=True)
    two.parent.mkdir(parents=True)
    one.write_text("# one\n")
    two.write_text("# two\n")
    settings = make_settings(tmp_path, skills=[str(skills)])
    service.upsert_scan(settings)
    service.run_audit(settings, judge=FakeJudge())
    one.write_text("# one changed\n")
    calls = []

    class CountingJudge(FakeJudge):
        def complete_tool(self, *, system, user, tool):
            calls.append(user)
            return super().complete_tool(system=system, user=user, tool=tool)

    row = next(
        item for item in service.artifacts_present(settings) if item["name"] == "one"
    )
    result = service.run_audit(
        settings, judge=CountingJudge(), artifact_ids=[row["id"]]
    )
    assert len(calls) == 1
    assert "name: one" in calls[0]
    assert result["audited"] == 1
    assert result["already"] == 1
    assert result["done"] == 2
    assert result["total"] == 2


def test_audit_rereads_enabled_models_per_file(tmp_path: Path):
    skill_a = tmp_path / "skills" / "one" / "SKILL.md"
    skill_b = tmp_path / "skills" / "two" / "SKILL.md"
    skill_a.parent.mkdir(parents=True)
    skill_b.parent.mkdir(parents=True)
    skill_a.write_text("# one\n")
    skill_b.write_text("# two\n")
    settings = make_settings(tmp_path, skills=[str(tmp_path / "skills")])
    settings.models.enabled = ["opus-5", "sonnet-5"]
    service.upsert_scan(settings)
    seen = []

    class RecordingJudge:
        model = "fake"

        def complete_tool(self, *, system, user, tool):
            required = tool["input_schema"]["properties"]["scores"]["required"]
            seen.append(list(required))
            return {
                "scores": {model: {"efficiency": 80, "bug": 80} for model in required},
                "findings": [],
            }

    def on_progress(p):
        if p.get("phase") == "scored" and p.get("done") == 1:
            settings.models.enabled = ["grok-4.6"]

    result = service.run_audit(
        settings, judge=RecordingJudge(), on_progress=on_progress
    )
    assert result["audited"] == 2
    assert seen[0] == ["opus-5", "sonnet-5"]
    assert seen[1] == ["grok-4.6"]
