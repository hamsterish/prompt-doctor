import httpx

from prompt_doctor.audit import relevant_rules
from prompt_doctor.ingest import merge_pack, week_id
from prompt_doctor.models import DEFAULT_ENABLED
from prompt_doctor.ruleset import (
    DOC_CHAR_LIMIT,
    build_pack,
    fetch_docs,
    html_to_text,
    load_house_rules,
    load_seed_pack,
    load_yaml,
    sources_path,
)
from tests.conftest import make_settings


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


def test_sources_cover_every_generation():
    sources = {s["id"] for s in load_yaml(sources_path())["sources"]}
    assert "claude-fable-5" in sources
    assert "claude-opus-5" in sources
    assert "claude-sonnet-5" in sources
    assert "cursor-grok-4-6" in sources
    for source_id in ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
        assert source_id in sources


def test_seed_has_rules_for_every_model_scored_by_default():
    covered = {model for rule in load_seed_pack()["rules"] for model in rule["models"]}
    assert set(DEFAULT_ENABLED) <= covered


def test_html_to_text_drops_scripts_and_keeps_prose():
    page = "<style>p{}</style><script>var x=1</script><h2>Effort</h2><p>Start at <b>medium</b> &amp; test.</p>"
    assert html_to_text(page) == "Effort\nStart at medium & test."


def _serve(handler):
    return {d["id"]: d for d in fetch_docs(transport=httpx.MockTransport(handler))}


def test_fetch_docs_downloads_markdown_but_cites_the_page():
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(200, text="# Guide", headers={"content-type": "text/markdown"})

    doc = _serve(handler)["claude-opus-5-5"]
    assert doc["text"] == "# Guide"
    assert doc["status"] == "ok"
    assert doc["url"].endswith("prompting-claude-opus-5-5")
    assert doc["url"] + ".md" in asked


def test_fetch_docs_keeps_advice_that_sits_after_a_lot_of_page_script():
    page = f"<script>{'x' * (DOC_CHAR_LIMIT * 2)}</script><p>The advice.</p>"
    docs = _serve(lambda _req: httpx.Response(200, html=page))
    assert docs["claude-shared"]["text"] == "The advice."
    assert docs["claude-shared"]["status"] == "ok"


def test_fetch_docs_reports_truncated_and_failed_sources():
    def handler(request):
        if "opus-5-5" in str(request.url):
            return httpx.Response(200, text="y" * (DOC_CHAR_LIMIT + 1))
        return httpx.Response(404)

    docs = _serve(handler)
    assert docs["claude-opus-5-5"]["status"] == "truncated"
    assert len(docs["claude-opus-5-5"]["text"]) == DOC_CHAR_LIMIT
    assert docs["claude-shared"]["status"] == "failed"


def test_build_pack_compiles_only_fetched_docs_and_records_status(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "prompt_doctor.ruleset.fetch_docs",
        lambda: [
            {"id": "a", "url": "https://a", "text": "advice", "status": "truncated"},
            {"id": "b", "url": "https://b", "text": "[fetch failed: 404]", "status": "failed"},
        ],
    )
    seen = {}

    class Compiler:
        def complete_tool(self, *, system, user, tool):
            seen["user"] = user
            return {"rules": [{"id": "shared/new"}]}

    pack = build_pack(make_settings(tmp_path), judge=Compiler())
    assert "https://a" in seen["user"]
    assert "https://b" not in seen["user"]
    assert [s["status"] for s in pack["sources"]] == ["truncated", "failed"]
    assert "shared/new" in {r["id"] for r in pack["rules"]}


def test_contradictions_survive_a_recompile_that_returns_nothing_about_them(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "prompt_doctor.ruleset.fetch_docs",
        lambda: [{"id": "a", "url": "https://a", "text": "advice", "status": "ok"}],
    )

    class Compiler:
        def complete_tool(self, *, system, user, tool):
            return {"rules": []}

    pack = build_pack(make_settings(tmp_path), judge=Compiler())
    assert "house/contradictions" in {r["id"] for r in pack["rules"]}


def test_obvious_advice_is_checked_for_every_model_in_skills_and_prompts(tmp_path):
    pack = build_pack(make_settings(tmp_path), use_network=False)
    for model in DEFAULT_ENABLED:
        for kind in ("skill", "prompt"):
            ids = {r["id"] for r in relevant_rules(pack, kind, model_ids=[model])}
            assert "house/obvious-advice" in ids
