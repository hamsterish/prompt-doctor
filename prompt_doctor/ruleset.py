from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import httpx
import yaml

from prompt_doctor.config import Settings
from prompt_doctor.ingest import compile_vendor_rules, dump_pack, load_pack, merge_pack, week_id
from prompt_doctor.llm import Judge

PACKAGE_RULES = Path(__file__).parent / "rules"
DOC_CHAR_LIMIT = 200_000


class _VisibleText(HTMLParser):
    """Keep what a reader would see. Docs pages are mostly script by weight."""

    SKIP = frozenset({"script", "style", "svg", "noscript", "template"})
    BREAK = frozenset({"p", "li", "tr", "pre", "div", "h1", "h2", "h3", "h4", "h5", "h6", "br"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.SKIP:
            self._skipping += 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def html_to_text(page: str) -> str:
    parser = _VisibleText()
    parser.feed(page)
    parser.close()
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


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


def fetch_docs(timeout: float = 30.0, *, transport: httpx.BaseTransport | None = None) -> list[dict]:
    sources = load_yaml(sources_path()).get("sources") or []
    docs: list[dict] = []
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "prompt-doctor/0.1"},
        transport=transport,
    ) as client:
        for source in sources:
            status = "ok"
            try:
                response = client.get(source.get("fetch") or source["url"])
                response.raise_for_status()
                text = response.text
                if "html" in response.headers.get("content-type", ""):
                    text = html_to_text(text)
                if len(text) > DOC_CHAR_LIMIT:
                    text = text[:DOC_CHAR_LIMIT]
                    status = "truncated"
            except httpx.HTTPError as exc:
                text = f"[fetch failed: {exc}]"
                status = "failed"
            docs.append({"id": source["id"], "url": source["url"], "text": text, "status": status})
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
    fetched = [d for d in docs if d["status"] != "failed"]
    vendor = [r for r in seed.get("rules", []) if not str(r.get("id", "")).startswith("house/")]
    if judge and fetched:
        vendor = compile_vendor_rules(judge, docs=fetched, previous=seed)
    sources = [{"id": d["id"], "url": d["url"], "status": d["status"]} for d in docs]
    return merge_pack(vendor_rules=vendor, house_rules=house, pack_id=pack_id, sources=sources)


def save_pack_files(settings: Settings, pack: dict) -> Path:
    text = dump_pack(pack)
    dest = settings.data_path() / "packs" / f"{pack['pack_id']}.yaml"
    dest.write_text(text)
    latest = settings.data_path() / "packs" / "latest.yaml"
    latest.write_text(text)
    return dest
