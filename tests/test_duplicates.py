from prompt_doctor.duplicates import deterministic_findings, repeated_blocks, unique_window
from prompt_doctor.scan import content_hash


def test_repeated_blocks_finds_copy_pasted_paragraph():
    text = (
        "Intro line.\n\n"
        "Always use a subagent to verify the result.\n\n"
        "Middle.\n\n"
        "Always use a subagent to verify the result.\n\n"
        "End.\n"
    )
    dups = repeated_blocks(text, min_len=20)
    assert dups == ["Always use a subagent to verify the result."]


def test_unique_window_prefers_second_copy():
    text = "AAA keep\n\nDUP LINE HERE\n\nmid\n\nDUP LINE HERE\n\nzzz\n"
    window = unique_window(text, "DUP LINE HERE", prefer_second=True)
    assert window
    assert text.count(window) == 1
    assert window.find("DUP LINE HERE") >= 0


def test_deterministic_duplicate_file(tmp_path):
    a = tmp_path / "one" / "SKILL.md"
    b = tmp_path / "two" / "SKILL.md"
    a.parent.mkdir()
    b.parent.mkdir()
    body = "# same\n\nAlways do the thing.\n"
    a.write_text(body)
    b.write_text(body)
    artifact = {"id": "skill-a", "kind": "skill", "name": "one", "path": str(a)}
    catalog = [
        {
            "id": "skill-b",
            "kind": "skill",
            "name": "two",
            "path": str(b),
            "content_hash": content_hash(body),
        }
    ]
    findings = deterministic_findings(artifact, body, catalog, model_ids=["opus-5"])
    assert any(f["rule_id"] == "house/duplicate-artifact" for f in findings)
    assert findings[0]["models"] == ["opus-5"]
    assert body.find(findings[0]["old_text"]) >= 0
