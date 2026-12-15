"""Target-model catalog. Enabled subset is per-user / per-env config.

The catalog is the known set Prompt Doctor can score. What this machine
actually uses lives in config `models.enabled`.
"""

import re

CATALOG: tuple[dict[str, str], ...] = (
    {"id": "fable-5.2", "label": "Fable 5.2"},
    {"id": "opus-5.5", "label": "Opus 5.5"},
    {"id": "sonnet-5.5", "label": "Sonnet 5.5"},
    {"id": "haiku-5.5", "label": "Haiku 5.5"},
    {"id": "fable-5", "label": "Fable 5"},
    {"id": "opus-5", "label": "Opus 5"},
    {"id": "sonnet-5", "label": "Sonnet 5"},
    {"id": "grok-4.6", "label": "Grok 4.6"},
    {"id": "haiku-4.5", "label": "Haiku 4.5"},
)

CATALOG_IDS: tuple[str, ...] = tuple(item["id"] for item in CATALOG)
LABELS: dict[str, str] = {item["id"]: item["label"] for item in CATALOG}

# What a fresh config scores against: the current generation. Older entries stay
# in the catalog so they can still be ticked.
DEFAULT_ENABLED: tuple[str, ...] = (
    "fable-5.2",
    "opus-5.5",
    "sonnet-5.5",
    "haiku-5.5",
    "grok-4.6",
)

Version = tuple[int, int]

_FAMILIES = ("opus", "sonnet", "haiku", "fable", "grok")
# Version numbers are one or two digits, so a dated suffix (20250805) never
# reads as one. It normally follows the family name; Claude 3 ids put it first.
_VERSION = r"(\d{1,2})(?:[.\-](\d{1,2}))?(?!\d)"
_FAMILY_PATTERN = re.compile(
    r"(?:^|[.\-_/])(" + "|".join(_FAMILIES) + r")(?:[.\-_]?" + _VERSION + r"|[.\-_]|$)",
    re.IGNORECASE,
)
_LEADING_VERSION = re.compile(r"(?:^|[.\-_/])" + _VERSION + r"[.\-_]$")


def _version(major: str | None, minor: str | None) -> Version | None:
    return (int(major), int(minor or 0)) if major else None


def _catalog_versions(family: str) -> list[tuple[Version, str]]:
    out = []
    for model_id in CATALOG_IDS:
        name, _, number = model_id.partition("-")
        if name == family:
            major, _, minor = number.partition(".")
            out.append(((int(major), int(minor or 0)), model_id))
    return sorted(out)


def known(model_id: str) -> bool:
    return model_id in LABELS


def resolve_target_model(model_id: str) -> str:
    """Map a catalog id or a platform/vendor model id to its catalog target.

    Accepts a catalog id as-is (`sonnet-5.5`). Otherwise reads the family and
    version out of the id (`claude-opus-5-5`, `eu.anthropic.claude-sonnet-5`).
    A version the catalog does not have goes to the next one up, or to the
    newest when there is none. A bare family name (`opus`) means the newest,
    the same way the Claude Code CLI reads it.
    """
    if model_id in LABELS:
        return model_id
    match = _FAMILY_PATTERN.search(model_id)
    if not match:
        raise ValueError(f"unknown target model: {model_id}. catalog: {', '.join(CATALOG_IDS)}")
    known_versions = _catalog_versions(match.group(1).lower())
    wanted = _version(match.group(2), match.group(3))
    if wanted is None:
        leading = _LEADING_VERSION.search(model_id[: match.start(1)])
        wanted = _version(leading.group(1), leading.group(2)) if leading else None
    if wanted is not None:
        for version, target in known_versions:
            if version >= wanted:
                return target
    return known_versions[-1][1]


def normalize_enabled(ids: list[str] | tuple[str, ...] | None, *, strict: bool = False) -> list[str]:
    """Keep caller order. None means the full catalog. Empty is invalid."""
    wanted = list(CATALOG_IDS) if ids is None else list(ids)
    if strict:
        unknown = [model_id for model_id in wanted if model_id not in LABELS]
        if unknown:
            raise ValueError(
                f"unknown model(s): {', '.join(unknown)}. catalog: {', '.join(CATALOG_IDS)}"
            )
    out = []
    seen: set[str] = set()
    for model_id in wanted:
        if model_id not in LABELS or model_id in seen:
            continue
        seen.add(model_id)
        out.append(model_id)
    if not out:
        raise ValueError("enable at least one model from the catalog")
    return out


def view(*, enabled: list[str]) -> dict:
    enabled_ids = normalize_enabled(enabled)
    return {
        "catalog": [dict(item) for item in CATALOG],
        "enabled": enabled_ids,
    }
