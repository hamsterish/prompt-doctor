from prompt_doctor.audit import audit_artifact, needs_verify, prune_payload, relevant_rules
from prompt_doctor.ingest import merge_pack
from prompt_doctor.ruleset import load_house_rules, load_seed_pack


class FakeJudge:
    def complete_tool(self, *, system, user, tool):
        assert "<artifact>" in user
        assert "<rules>" in system
        assert "<rules>" not in user
        assert "opus-5/no-extra-verify" in system or "rules" in system
        return {
            "scores": {
                "fable-5": {"efficiency": 88, "bug": 90},
                "opus-5": {"efficiency": 42, "bug": 90},
                "sonnet-5": {"efficiency": 85, "bug": 90},
                "grok-4.6": {"efficiency": 80, "bug": 88},
            },
            "findings": [
                {
                    "rule_id": "opus-5/no-extra-verify",
                    "models": ["opus-5"],
                    "axis": "efficiency",
                    "severity": "high",
                    "title": "drop extra verify",
                    "why": "Opus 5 already verifies; this wastes tokens.",
                    "old_text": "use a subagent to verify",
                    "new_text": "",
                }
            ],
        }


def test_audit_artifact_uses_judge_payload():
    pack = merge_pack(
        vendor_rules=load_seed_pack()["rules"],
        house_rules=load_house_rules(),
        pack_id="test",
        sources=[],
    )
    payload = audit_artifact(
        FakeJudge(),
        artifact={"kind": "skill", "name": "demo", "path": "/tmp/SKILL.md"},
        text="Always use a subagent to verify the result.\n",
        pack=pack,
    )
    assert payload["scores"]["opus-5"]["efficiency"] == 42
    assert payload["findings"][0]["old_text"] == "use a subagent to verify"


def test_relevant_rules_skip_models_not_enabled():
    pack = {
        "rules": [
            {"id": "shared/keep", "models": [], "kinds": ["skill"]},
            {"id": "grok-4.6/only", "models": ["grok-4.6"], "kinds": ["skill"]},
            {"id": "opus-5/only", "models": ["opus-5"], "kinds": ["skill"]},
        ]
    }
    ids = {rule["id"] for rule in relevant_rules(pack, "skill", model_ids=["opus-5"])}
    assert ids == {"shared/keep", "opus-5/only"}


def test_prune_payload_drops_disabled_models():
    payload = prune_payload(
        {
            "scores": {
                "opus-5": {"efficiency": 40, "bug": 90},
                "grok-4.6": {"efficiency": 10, "bug": 10},
            },
            "findings": [
                {"rule_id": "grok-4.6/x", "models": ["grok-4.6"], "old_text": "a"},
                {"rule_id": "opus-5/y", "models": ["opus-5"], "old_text": "b"},
                {"rule_id": "shared/z", "models": [], "old_text": "c"},
            ],
        },
        ["opus-5"],
    )
    assert list(payload["scores"]) == ["opus-5"]
    assert [f["rule_id"] for f in payload["findings"]] == ["opus-5/y", "shared/z"]
    assert payload["findings"][1]["models"] == ["opus-5"]


def test_audit_artifact_scopes_tool_to_enabled_models():
    seen = {}

    class RecordingJudge:
        def complete_tool(self, *, system, user, tool):
            seen["required"] = tool["input_schema"]["properties"]["scores"]["required"]
            seen["system"] = system
            seen["user"] = user
            return {
                "scores": {
                    "opus-5": {"efficiency": 50, "bug": 90},
                    "grok-4.6": {"efficiency": 1, "bug": 1},
                },
                "findings": [],
            }

    pack = merge_pack(
        vendor_rules=load_seed_pack()["rules"],
        house_rules=load_house_rules(),
        pack_id="test",
        sources=[],
    )
    payload = audit_artifact(
        RecordingJudge(),
        artifact={"kind": "skill", "name": "demo", "path": "/tmp/SKILL.md"},
        text="Always use a subagent to verify the result.\n",
        pack=pack,
        model_ids=["opus-5"],
    )
    assert seen["required"] == ["opus-5"]
    assert "Score only: opus-5" in seen["system"]
    assert "<rules>" in seen["system"]
    assert "<rules>" not in seen["user"]
    assert "<artifact>" in seen["user"]
    assert list(payload["scores"]) == ["opus-5"]


def test_needs_verify_only_when_flagged():
    clean = {
        "scores": {
            "fable-5": {"efficiency": 80, "bug": 80},
            "opus-5": {"efficiency": 80, "bug": 80},
            "sonnet-5": {"efficiency": 80, "bug": 80},
            "grok-4.6": {"efficiency": 80, "bug": 80},
        },
        "findings": [],
    }
    assert needs_verify(clean, [], mode="never") is False
    assert needs_verify(clean, [], mode="flagged") is False
    assert needs_verify(clean, [], mode="always") is True
    dirty = {
        **clean,
        "findings": [{"severity": "high", "old_text": "x"}],
    }
    assert needs_verify(dirty, [], mode="flagged") is True

