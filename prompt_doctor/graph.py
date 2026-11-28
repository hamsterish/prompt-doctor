"""Extract prompt text out of agent-graph JSON (e.g. `graphs/**/*.json`).

A graph node's `instanceConfiguration.prompt` / `.systemPrompt` is either a
plain Mustache string (auditable) or an object — a reference to a shared
prompt (`{ref, version}`) or a preset marker (`{preset: ...}`) — which is not
inline text and is skipped.
"""

from __future__ import annotations

import json
from typing import Any

PROMPT_FIELDS = ("prompt", "systemPrompt")

_WS = " \t\n\r"
_SCALAR_END = set(",}] \t\n\r")


def _skip_ws(s: str, i: int) -> int:
    n = len(s)
    while i < n and s[i] in _WS:
        i += 1
    return i


def _skip_value(s: str, i: int) -> int:
    """Return the index just past the JSON value starting at s[i].

    Treats `{`/`[` and `}`/`]` as one interchangeable depth counter — valid
    JSON is properly nested, so depth still reaches zero exactly when the
    value's own closing bracket does, without needing to check bracket type.
    Strings are skipped with `json.decoder.scanstring` so a brace or bracket
    character inside prompt text (common — prompts often quote JSON-like
    text) never perturbs the count.
    """
    n = len(s)
    i = _skip_ws(s, i)
    if i >= n:
        return i
    c = s[i]
    if c == '"':
        _, end = json.decoder.scanstring(s, i + 1)
        return end
    if c in "{[":
        depth = 1
        j = i + 1
        while j < n and depth > 0:
            ch = s[j]
            if ch == '"':
                _, j = json.decoder.scanstring(s, j + 1)
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
            j += 1
        return j
    j = i
    while j < n and s[j] not in _SCALAR_END:
        j += 1
    return j


def _iter_object_pairs(s: str, i: int):
    """Yield (key, key_start, value_start) for each pair of the object at
    s[i] == '{', in source order. Bails out (stops yielding) on anything
    that doesn't look like well-formed JSON at that position — callers treat
    "not found" the same as "malformed", since the line lookup is best-effort.
    """
    n = len(s)
    i = _skip_ws(s, i + 1)
    if i < n and s[i] == "}":
        return
    while True:
        i = _skip_ws(s, i)
        if i >= n or s[i] != '"':
            return
        key_start = i
        key, i = json.decoder.scanstring(s, i + 1)
        i = _skip_ws(s, i)
        if i >= n or s[i] != ":":
            return
        i = _skip_ws(s, i + 1)
        value_start = i
        yield key, key_start, value_start
        i = _skip_ws(s, _skip_value(s, value_start))
        if i < n and s[i] == ",":
            i += 1
            continue
        return


def _iter_array_items(s: str, i: int):
    """Yield (index, value_start) for each element of the array at s[i] == '['."""
    n = len(s)
    i = _skip_ws(s, i + 1)
    if i < n and s[i] == "]":
        return
    idx = 0
    while True:
        i = _skip_ws(s, i)
        if i >= n:
            return
        yield idx, i
        i = _skip_ws(s, _skip_value(s, i))
        if i < n and s[i] == ",":
            i += 1
            idx += 1
            continue
        return


def _field_key_line(raw: str, node_index: int, field: str) -> int | None:
    """1-based physical line of `nodes[node_index].instanceConfiguration.<field>`'s
    key in `raw` — the raw JSON text, not the parsed structure — or None if
    `raw` doesn't line up with that path (malformed, or drifted from what was
    already parsed into `data`).
    """
    n = len(raw)
    i = _skip_ws(raw, 0)
    if i >= n or raw[i] != "{":
        return None
    nodes_start = None
    for key, _key_start, value_start in _iter_object_pairs(raw, i):
        if key == "nodes":
            nodes_start = value_start
            break
    if nodes_start is None or raw[nodes_start] != "[":
        return None
    node_start = None
    for idx, item_start in _iter_array_items(raw, nodes_start):
        if idx == node_index:
            node_start = item_start
            break
    if node_start is None or raw[node_start] != "{":
        return None
    config_start = None
    for key, _key_start, value_start in _iter_object_pairs(raw, node_start):
        if key == "instanceConfiguration":
            config_start = value_start
            break
    if config_start is None or raw[config_start] != "{":
        return None
    for key, key_start, _value_start in _iter_object_pairs(raw, config_start):
        if key == field:
            return raw.count("\n", 0, key_start) + 1
    return None


def extract_graph_prompts(data: Any, raw: str | None = None) -> list[dict[str, Any]]:
    """Return [{json_path, text, line}, ...] for every plain-string prompt field.

    `json_path` matches the shape used elsewhere for graphs, e.g.
    `nodes[0].instanceConfiguration.prompt`, so a finding can cite it.

    `line` is the 1-based physical line in `raw` (the raw JSON text) where
    that field's key sits — every finding on this one extracted prompt string
    shares this line, since the whole prompt (JSON strings can't contain a
    literal newline) lives on exactly that line of the file on disk. Pass
    `raw` when it's available; without it (or if the raw text doesn't line
    up with `data`) `line` falls back to 1.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return out
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        config = node.get("instanceConfiguration")
        if not isinstance(config, dict):
            continue
        for field in PROMPT_FIELDS:
            value = config.get(field)
            if isinstance(value, str) and value.strip():
                line = _field_key_line(raw, i, field) if raw is not None else None
                out.append(
                    {
                        "json_path": f"nodes[{i}].instanceConfiguration.{field}",
                        "text": value,
                        "line": line if line is not None else 1,
                    }
                )
    return out
