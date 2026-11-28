from prompt_doctor.ingest import merge_pack, week_id
from prompt_doctor.ruleset import load_house_rules, load_seed_pack, load_yaml, sources_path


def test_seed_and_house_merge_without_duplicate_ids():
    seed = load_seed_pack()
    house = load_house_rules()
    pack = merge_pack(
        vendor_rules=seed["rules"],
        house_rules=house,
        pack_id=week_id(),
        sources=seed.get("sources") or [],
    )
    ids = [r["id"] for r in pack["rules"]]
    assert len(ids) == len(set(ids))
    assert any(i.startswith("house/") for i in ids)
    assert any(i.startswith("fable-5/") for i in ids)
    assert any(i.startswith("opus-5/") for i in ids)
    assert any(i.startswith("sonnet-5/") for i in ids)
    assert any(i.startswith("grok-4.6/") for i in ids)


def test_sources_cover_the_four_models():
    sources = {s["id"] for s in load_yaml(sources_path())["sources"]}
    assert "claude-fable-5" in sources
    assert "claude-opus-5" in sources
    assert "claude-sonnet-5" in sources
    assert "cursor-grok-4-6" in sources
