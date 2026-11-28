from prompt_doctor.diffing import line_diff


def test_line_diff_replace():
    hunks = line_diff("keep\nold\n", "keep\nnew\n")
    types = [h["type"] for h in hunks if h["text"]]
    assert "eq" in types
    assert "del" in types
    assert "ins" in types
