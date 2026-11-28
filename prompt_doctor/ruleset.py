from __future__ import annotations

from pathlib import Path

import httpx
import yaml

from prompt_doctor.config import Settings
from prompt_doctor.ingest import compile_vendor_rules, dump_pack, load_pack, merge_pack, week_id
from prompt_doctor.llm import Judge

PACKAGE_RULES = Path(__file__).parent / "rules"


def sources_path() -> Path:
    return PACKAGE_RULES / "sources.yaml"


def seed_path() -> Path:
    return PACKAGE_RULES / "seed.yaml"


def house_path() -> Path:
    return PACKAGE_RULES / "house.yaml"


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def load_house_rules() -> list[dict]:
    data = load_yaml(house_path())
    return list(data.get("rules") or [])


def load_seed_pack() -> dict:
    return load_pack(seed_path().read_text())


def fetch_docs(timeout: float = 30.0) -> list[dict]:
    sources = load_yaml(sources_path()).get("sources") or []
    docs: list[dict] = []
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "prompt-doctor/0.1"}) as client:
        for source in sources:
            url = source["url"]
            try:
                response = client.get(url)
                response.raise_for_status()
                text = response.text
            except httpx.HTTPError as exc:
                text = f"[fetch failed: {exc}]"
            docs.append({"id": source["id"], "url": url, "text": text[:200_000]})
    return docs


def build_pack(settings: Settings, *, use_network: bool = True, judge: Judge | None = None) -> dict:
    house = load_house_rules()
    seed = load_seed_pack()
    sources_meta = load_yaml(sources_path()).get("sources") or []
    pack_id = week_id()
    if not use_network:
        return merge_pack(
            vendor_rules=[r for r in seed.get("rules", []) if not str(r.get("id", "")).startswith("house/")],
            house_rules=house,
            pack_id=pack_id,
            sources=[{"id": s["id"], "url": s["url"], "status": "seed"} for s in sources_meta],
        )

    docs = fetch_docs()
    failed = [d for d in docs if d["text"].startswith("[fetch failed")]
    vendor = [r for r in seed.get("rules", []) if not str(r.get("id", "")).startswith("house/")]
    if judge and any(not d["text"].startswith("[fetch failed") for d in docs):
        vendor = compile_vendor_rules(judge, docs=[d for d in docs if not d["text"].startswith("[fetch failed")], previous=seed)
    sources = []
    for doc in docs:
        sources.append(
            {
                "id": doc["id"],
                "url": doc["url"],
                "status": "failed" if doc["text"].startswith("[fetch failed") else "ok",
            }
        )
    if failed and not vendor:
        vendor = [r for r in seed.get("rules", []) if not str(r.get("id", "")).startswith("house/")]
    return merge_pack(vendor_rules=vendor, house_rules=house, pack_id=pack_id, sources=sources)


def save_pack_files(settings: Settings, pack: dict) -> Path:
    text = dump_pack(pack)
    dest = settings.data_path() / "packs" / f"{pack['pack_id']}.yaml"
    dest.write_text(text)
    latest = settings.data_path() / "packs" / "latest.yaml"
    latest.write_text(text)
    return dest
