"""Target-model catalog. Enabled subset is per-user / per-env config.

The catalog is the known set Prompt Doctor can score. What this machine
actually uses lives in config `models.enabled`.
"""

import re

CATALOG: tuple[dict[str, str], ...] = (
    {"id": "fable-5", "label": "Fable 5"},
    {"id": "opus-5", "label": "Opus 5"},
    {"id": "sonnet-5", "label": "Sonnet 5"},
    {"id": "grok-4.6", "label": "Grok 4.6"},
    {"id": "haiku-4.5", "label": "Haiku 4.5"},
)

CATALOG_IDS: tuple[str, ...] = tuple(item["id"] for item in CATALOG)
LABELS: dict[str, str] = {item["id"]: item["label"] for item in CATALOG}

# Vendor/platform model ids drift (dated snapshots, region prefixes, point
# releases); the family name inside them does not. Map family -> the one
# catalog entry Prompt Doctor scores against for that family.
_FAMILY_TO_CATALOG: dict[str, str] = {
    "opus": "opus-5",
    "sonnet": "sonnet-5",
    "haiku": "haiku-4.5",
    "fable": "fable-5",
    "grok": "grok-4.6",
}
_FAMILY_PATTERN = re.compile(
    r"(?:^|[.\-_/])(" + "|".join(_FAMILY_TO_CATALOG) + r")(?:[.\-_]|$|(?=\d))",
    re.IGNORECASE,
)


def known(model_id: str) -> bool:
    return model_id in LABELS


def resolve_target_model(model_id: str) -> str:
    """Map a catalog id or a platform/vendor model id to its catalog target.

    Accepts a catalog id as-is (`sonnet-5`). Otherwise looks for a known
    model family anywhere in the id (`claude-sonnet-4-5`, `claude-sonnet-4-6`,
    `eu.anthropic.claude-sonnet-5`) and resolves to that family's current
    catalog entry, regardless of the vendor version string attached to it.
    """
    if model_id in LABELS:
        return model_id
    match = _FAMILY_PATTERN.search(model_id)
    if match:
        return _FAMILY_TO_CATALOG[match.group(1).lower()]
    raise ValueError(f"unknown target model: {model_id}. catalog: {', '.join(CATALOG_IDS)}")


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
