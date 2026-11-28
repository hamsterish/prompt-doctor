from __future__ import annotations

import difflib


def line_diff(old: str, new: str) -> list[dict[str, str]]:
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    hunks: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            hunks.append({"type": "eq", "text": "\n".join(old_lines[i1:i2])})
        elif tag == "delete":
            hunks.append({"type": "del", "text": "\n".join(old_lines[i1:i2])})
        elif tag == "insert":
            hunks.append({"type": "ins", "text": "\n".join(new_lines[j1:j2])})
        elif tag == "replace":
            hunks.append({"type": "del", "text": "\n".join(old_lines[i1:i2])})
            hunks.append({"type": "ins", "text": "\n".join(new_lines[j1:j2])})
    return hunks
