import pytest

from prompt_doctor.config import Settings
from prompt_doctor.models import (
    CATALOG_IDS,
    DEFAULT_ENABLED,
    normalize_enabled,
    resolve_target_model,
    view,
)


def test_normalize_none_is_full_catalog():
    assert normalize_enabled(None) == list(CATALOG_IDS)


def test_normalize_empty_rejected():
    with pytest.raises(ValueError, match="at least one"):
        normalize_enabled([])


def test_normalize_unknown_dropped_unless_strict():
    assert normalize_enabled(["opus-5", "nope"]) == ["opus-5"]
    with pytest.raises(ValueError, match="unknown"):
        normalize_enabled(["opus-5", "nope"], strict=True)


def test_normalize_preserves_caller_order_and_drops_dupes():
    assert normalize_enabled(["grok-4.6", "fable-5", "fable-5"]) == ["grok-4.6", "fable-5"]


def test_view_shape():
    data = view(enabled=["sonnet-5"])
    assert [item["id"] for item in data["catalog"]] == list(CATALOG_IDS)
    assert data["enabled"] == ["sonnet-5"]


def test_catalog_includes_haiku_4_5():
    assert "haiku-4.5" in CATALOG_IDS


def test_resolve_target_model_accepts_catalog_id_as_is():
    for model_id in CATALOG_IDS:
        assert resolve_target_model(model_id) == model_id


@pytest.mark.parametrize(
    ("platform_id", "expected"),
    [
        ("claude-sonnet-4-5", "sonnet-5"),
        ("claude-sonnet-4-6", "sonnet-5"),
        ("eu.anthropic.claude-sonnet-5", "sonnet-5"),
        ("claude-opus-4-8", "opus-5"),
        ("claude-opus-4-7", "opus-5"),
        ("claude-haiku-4-5", "haiku-4.5"),
        ("claude-fable-5", "fable-5"),
        ("us.anthropic.claude-opus-4-1-20250805", "opus-5"),
        ("claude-opus-5-20260101", "opus-5"),
        ("claude-opus-5-5", "opus-5.5"),
        ("claude-sonnet-5-5", "sonnet-5.5"),
        ("claude-haiku-5-5", "haiku-5.5"),
        ("claude-fable-5-2", "fable-5.2"),
        ("claude-fable-5-1", "fable-5.2"),
        ("eu.anthropic.claude-opus-5-5-20260901", "opus-5.5"),
        ("claude-opus-9", "opus-5.5"),
        ("claude-3-5-haiku-20241022", "haiku-4.5"),
        ("opus", "opus-5.5"),
    ],
)
def test_resolve_target_model_maps_platform_ids_by_family_and_version(platform_id, expected):
    assert resolve_target_model(platform_id) == expected


def test_resolve_target_model_unknown_id_lists_catalog():
    with pytest.raises(ValueError, match="unknown target model") as exc_info:
        resolve_target_model("gpt-9-turbo")
    for model_id in CATALOG_IDS:
        assert model_id in str(exc_info.value)


def test_fresh_config_scores_the_current_generation_only():
    enabled = Settings().enabled_models()
    assert enabled == list(DEFAULT_ENABLED)
    assert "opus-5.5" in enabled
    assert "opus-5" not in enabled
