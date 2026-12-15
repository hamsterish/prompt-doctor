from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from prompt_doctor.models import DEFAULT_ENABLED, normalize_enabled

KIND_IDS = ("skill", "prompt", "memory", "lesson")
KIND_ALIASES = {
    "skill": "skill",
    "skills": "skill",
    "prompt": "prompt",
    "prompts": "prompt",
    "memory": "memory",
    "memories": "memory",
    "lesson": "lesson",
    "lessons": "lesson",
}


def expand(path: str) -> Path:
    return Path(path).expanduser().resolve()


def collapse_home(path: str | Path) -> str:
    resolved = expand(str(path))
    try:
        rel = resolved.relative_to(Path.home().resolve())
    except ValueError:
        return str(resolved)
    return str(Path("~") / rel)


def normalize_kinds(value: Any) -> list[str]:
    if value is None or value == "" or value == "all":
        return list(KIND_IDS)
    if isinstance(value, str):
        value = [value]
    seen: set[str] = set()
    for raw in value:
        key = KIND_ALIASES.get(str(raw).strip().lower())
        if not key:
            raise ValueError(f"unknown kind: {raw}")
        seen.add(key)
    return [k for k in KIND_IDS if k in seen]


def parse_kinds_arg(value: str | None, *, default_all: bool = False) -> list[str]:
    """Parse a CLI/UI kinds string. 'none' / 'off' means the folder contributes nothing."""
    if value is None:
        if default_all:
            return list(KIND_IDS)
        raise ValueError("kinds required")
    text = str(value).strip().lower()
    if text in {"", "none", "off", "-"}:
        return []
    parts = [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]
    if not parts:
        return []
    return normalize_kinds(parts)


def match_spot(spots: list[ScanSpot] | list[dict[str, Any]], path: str) -> int:
    key = str(expand(path))
    for i, spot in enumerate(spots):
        raw = spot.path if isinstance(spot, ScanSpot) else str(spot.get("path") or "")
        try:
            if str(expand(raw)) == key:
                return i
        except OSError:
            if raw == path:
                return i
    return -1


class ScanSpot(BaseModel):
    path: str
    kinds: list[str] = Field(default_factory=lambda: list(KIND_IDS))

    @field_validator("kinds", mode="before")
    @classmethod
    def _kinds(cls, value: Any) -> list[str]:
        return normalize_kinds(value)


def default_scan_spots() -> list[ScanSpot]:
    return [
        ScanSpot(path="~/.claude", kinds=list(KIND_IDS)),
        ScanSpot(path="~/.cursor", kinds=list(KIND_IDS)),
    ]


class JudgeConfig(BaseModel):
    backend: str = "claude-cli"
    # Orchestrator (Opus) verifies flagged worker output. Workers (Sonnet) do the per-file audit.
    model: str = "opus"
    worker_model: str = "sonnet"
    effort: str = "high"
    verify_effort: str = "medium"
    verify: str = "flagged"  # flagged | always | never
    cli: str = "claude"
    timeout_s: int = 300
    max_tokens: int = 16384
    # backend "api" only: alias ("opus"/"sonnet"/...) -> concrete API model id.
    # Overrides/extends llm.DEFAULT_API_MODEL_ALIASES, e.g. to point at a
    # LiteLLM gateway's own model names.
    api_models: dict[str, str] = Field(default_factory=dict)


class ModelsConfig(BaseModel):
    enabled: list[str] = Field(default_factory=lambda: list(DEFAULT_ENABLED))


class BenchTopic(BaseModel):
    id: str
    title: str
    prompt: str


def _default_topics() -> list[BenchTopic]:
    return [
        BenchTopic.model_validate(item)
        for item in __import__("prompt_doctor.bench", fromlist=["DEFAULT_TOPICS"]).DEFAULT_TOPICS
    ]


class BenchConfig(BaseModel):
    cwd: str = "."
    model: str = "sonnet"
    effort: str = "high"
    repeats: int = 3
    timeout_s: int = 600
    topics: list[BenchTopic] = Field(default_factory=_default_topics)

    @field_validator("repeats")
    @classmethod
    def _repeats(cls, value: int) -> int:
        if value < 1:
            raise ValueError("bench.repeats must be at least 1")
        return value


class CompareConfig(BaseModel):
    cwd: str = "."
    model: str = "sonnet-5.5"
    effort: str = "high"
    repeats: int = 3
    timeout_s: int = 600
    topics: list[BenchTopic] = Field(default_factory=_default_topics)

    @field_validator("repeats")
    @classmethod
    def _repeats(cls, value: int) -> int:
        if value < 1:
            raise ValueError("compare.repeats must be at least 1")
        return value


class ScanConfig(BaseModel):
    skills: list[str] = Field(default_factory=list)
    prompts: list[str] = Field(default_factory=list)
    memories: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    # When non-empty, this is the scan source of truth. Empty means derive
    # spots from skills / prompts / memories / projects.
    spots: list[ScanSpot] = Field(default_factory=default_scan_spots)
    excludes: list[str] = Field(
        default_factory=lambda: [
            "**/node_modules/**",
            "**/.git/**",
            "**/dist/**",
            "**/.venv/**",
            "**/__pycache__/**",
            "**/deps/**",
            "**/.token-optimizer/**",
            "**/prompt-doctor/**",
        ]
    )
    # Empty = all configured roots. Each entry is a directory: scan/audit that
    # tree plus prompt files sitting in parent directories (CLAUDE.md walking up).
    scope: list[str] = Field(default_factory=list)

    @field_validator("scope", mode="before")
    @classmethod
    def _coerce_scope(cls, value: Any) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [value]
        return list(value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PROMPT_DOCTOR_", extra="ignore", env_nested_delimiter="__"
    )

    data_dir: str = "~/.prompt-doctor"
    bind: str = "127.0.0.1"
    port: int = 8787
    anthropic_api_key: str | None = None
    anthropic_base_url: str | None = None
    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    scan: ScanConfig = Field(default_factory=ScanConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    bench: BenchConfig = Field(default_factory=BenchConfig)
    compare: CompareConfig = Field(default_factory=CompareConfig)
    config_path: str | None = None

    def enabled_models(self) -> list[str]:
        return normalize_enabled(self.models.enabled)

    def scope_paths(self) -> list[Path]:
        return [expand(p) for p in self.scan.scope if p]

    def config_file_path(self) -> Path:
        return expand(self.config_path) if self.config_path else default_config_path()

    def data_path(self) -> Path:
        path = expand(self.data_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / "backups").mkdir(exist_ok=True)
        (path / "packs").mkdir(exist_ok=True)
        (path / "docs").mkdir(exist_ok=True)
        return path

    def db_path(self) -> Path:
        return self.data_path() / "prompt-doctor.db"


def default_config_path() -> Path:
    return expand("~/.prompt-doctor/config.yaml")


def load_settings(config_path: Path | None = None) -> Settings:
    path = config_path or default_config_path()
    raw: dict[str, Any] = {}
    if path.exists():
        loaded = yaml.safe_load(path.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"config at {path} must be a mapping")
        raw = loaded
    settings = Settings.model_validate(raw)
    if not settings.anthropic_api_key:
        import os

        settings.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not settings.anthropic_base_url:
        import os

        settings.anthropic_base_url = os.environ.get("ANTHROPIC_BASE_URL")
    settings.models.enabled = normalize_enabled(settings.models.enabled)
    if not settings.config_path:
        settings.config_path = str(path)
    return settings


def persist_enabled_models(enabled: list[str], *, config_path: Path | None = None) -> list[str]:
    """Write only the models.enabled key so other local config is left alone."""
    path = config_path or default_config_path()
    ids = normalize_enabled(enabled, strict=True)
    raw: dict[str, Any] = {}
    if path.exists():
        loaded = yaml.safe_load(path.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"config at {path} must be a mapping")
        raw = loaded
    models = raw.get("models") if isinstance(raw.get("models"), dict) else {}
    models["enabled"] = ids
    raw["models"] = models
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return ids


def resolved_spots(cfg: ScanConfig) -> list[ScanSpot]:
    """Effective scan spots. Explicit spots win; otherwise merge the old lists."""
    if cfg.spots:
        return list(cfg.spots)
    by_key: dict[str, set[str]] = {}
    display: dict[str, str] = {}

    def add(path: str, *kinds: str) -> None:
        if not path:
            return
        key = str(expand(path))
        display.setdefault(key, path)
        by_key.setdefault(key, set()).update(kinds)

    for path in cfg.skills:
        add(path, "skill")
    for path in cfg.prompts:
        add(path, "prompt")
    for path in cfg.memories:
        add(path, "memory")
    for path in cfg.projects:
        add(path, *KIND_IDS)
    return [ScanSpot(path=display[key], kinds=[k for k in KIND_IDS if k in kinds]) for key, kinds in by_key.items()]


def _project_lists(spots: list[ScanSpot]) -> dict[str, list[str]]:
    skills: list[str] = []
    prompts: list[str] = []
    memories: list[str] = []
    projects: list[str] = []
    for spot in spots:
        kinds = set(spot.kinds)
        if not kinds:
            continue
        if kinds == {"skill"}:
            skills.append(spot.path)
        elif kinds == {"prompt"}:
            prompts.append(spot.path)
        elif kinds == {"memory"}:
            memories.append(spot.path)
        else:
            projects.append(spot.path)
    return {
        "skills": skills,
        "prompts": prompts,
        "memories": memories,
        "projects": projects,
    }


def persist_scan_spots(
    spots: list[dict[str, Any]] | None,
    *,
    config_path: Path | None = None,
    must_exist: bool = True,
) -> list[dict[str, Any]]:
    """Write scan.spots and keep the old path lists in sync for yaml readers."""
    path = config_path or default_config_path()
    cleaned: list[ScanSpot] = []
    seen: set[str] = set()
    for raw in spots or []:
        if not isinstance(raw, dict):
            raise ValueError("each spot needs a path")
        raw_path = str(raw.get("path") or "").strip()
        if not raw_path:
            raise ValueError("each spot needs a path")
        chosen = expand(raw_path)
        if must_exist and not chosen.exists():
            raise ValueError(f"not found: {raw.get('path')}")
        if chosen.exists() and not chosen.is_dir() and not chosen.is_file():
            raise ValueError(f"not a folder or file: {raw.get('path')}")
        key = str(chosen)
        kinds = normalize_kinds(raw.get("kinds"))
        if key in seen:
            for existing in cleaned:
                if str(expand(existing.path)) == key:
                    existing.kinds = [k for k in KIND_IDS if k in set(existing.kinds) | set(kinds)]
                    break
            continue
        seen.add(key)
        cleaned.append(ScanSpot(path=collapse_home(chosen), kinds=kinds))
    lists = _project_lists(cleaned)
    raw_cfg = _load_raw(path)
    scan = raw_cfg.get("scan") if isinstance(raw_cfg.get("scan"), dict) else {}
    if cleaned:
        scan["spots"] = [{"path": s.path, "kinds": s.kinds} for s in cleaned]
    else:
        scan.pop("spots", None)
    scan.update(lists)
    raw_cfg["scan"] = scan
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw_cfg, sort_keys=False))
    return [{"path": s.path, "kinds": s.kinds} for s in cleaned]


def apply_spots_to_settings(settings: Settings, spots: list[dict[str, Any]]) -> None:
    models = [ScanSpot.model_validate(item) for item in spots]
    settings.scan.spots = models
    lists = _project_lists(models)
    settings.scan.skills = lists["skills"]
    settings.scan.prompts = lists["prompts"]
    settings.scan.memories = lists["memories"]
    settings.scan.projects = lists["projects"]


def persist_scan_scope(paths: list[str] | None, *, config_path: Path | None = None) -> list[str]:
    """Write only scan.scope. Empty list clears it back to the default roots."""
    path = config_path or default_config_path()
    values: list[str] = []
    seen: set[str] = set()
    for raw in paths or []:
        chosen = expand(raw)
        if not chosen.exists() or not chosen.is_dir():
            raise ValueError(f"not a directory: {raw}")
        key = str(chosen)
        if key in seen:
            continue
        seen.add(key)
        values.append(key)
    raw: dict[str, Any] = {}
    if path.exists():
        loaded = yaml.safe_load(path.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"config at {path} must be a mapping")
        raw = loaded
    scan = raw.get("scan") if isinstance(raw.get("scan"), dict) else {}
    if values:
        scan["scope"] = values
    else:
        scan.pop("scope", None)
    raw["scan"] = scan
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return values


def _load_raw(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    loaded = yaml.safe_load(path.read_text()) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"config at {path} must be a mapping")
    return loaded


def persist_bench(
    *,
    cwd: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    repeats: int | None = None,
    topics: list[dict] | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Write only bench keys. Missing fields keep their current values."""
    from prompt_doctor.bench import DEFAULT_TOPICS

    path = config_path or default_config_path()
    raw = _load_raw(path)
    bench = raw.get("bench") if isinstance(raw.get("bench"), dict) else {}
    if cwd is not None:
        chosen = expand(cwd)
        if not chosen.exists() or not chosen.is_dir():
            raise ValueError(f"not a directory: {cwd}")
        bench["cwd"] = str(chosen)
    if model is not None:
        bench["model"] = model.strip() or "sonnet"
    if effort is not None:
        bench["effort"] = effort.strip() or "high"
    if repeats is not None:
        if repeats < 1:
            raise ValueError("repeats must be at least 1")
        bench["repeats"] = repeats
    if topics is not None:
        cleaned = []
        seen: set[str] = set()
        for item in topics:
            title = str(item.get("title") or "").strip()
            prompt = str(item.get("prompt") or "").strip()
            if not prompt:
                continue
            topic_id = str(item.get("id") or title or "topic").strip()
            topic_id = topic_id.lower().replace(" ", "-")
            base = topic_id
            n = 2
            while topic_id in seen:
                topic_id = f"{base}-{n}"
                n += 1
            seen.add(topic_id)
            cleaned.append({"id": topic_id, "title": title or topic_id, "prompt": prompt})
        if not cleaned:
            raise ValueError("add at least one topic with a prompt")
        bench["topics"] = cleaned
    if "topics" not in bench:
        bench["topics"] = list(DEFAULT_TOPICS)
    raw["bench"] = bench
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return BenchConfig.model_validate(bench).model_dump()


def persist_compare(
    *,
    cwd: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    repeats: int | None = None,
    topics: list[dict] | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Write only compare keys. Missing fields keep their current values."""
    from prompt_doctor.bench import DEFAULT_TOPICS

    path = config_path or default_config_path()
    raw = _load_raw(path)
    compare = raw.get("compare") if isinstance(raw.get("compare"), dict) else {}
    if cwd is not None:
        chosen = expand(cwd)
        if not chosen.exists() or not chosen.is_dir():
            raise ValueError(f"not a directory: {cwd}")
        compare["cwd"] = str(chosen)
    if model is not None:
        text = model.strip()
        if not text:
            raise ValueError("model is required")
        compare["model"] = text
    if effort is not None:
        compare["effort"] = effort.strip() or "high"
    if repeats is not None:
        if repeats < 1:
            raise ValueError("repeats must be at least 1")
        compare["repeats"] = repeats
    if topics is not None:
        cleaned = []
        seen: set[str] = set()
        for item in topics:
            title = str(item.get("title") or "").strip()
            prompt = str(item.get("prompt") or "").strip()
            if not prompt:
                continue
            topic_id = str(item.get("id") or title or "topic").strip()
            topic_id = topic_id.lower().replace(" ", "-")
            base = topic_id
            n = 2
            while topic_id in seen:
                topic_id = f"{base}-{n}"
                n += 1
            seen.add(topic_id)
            cleaned.append({"id": topic_id, "title": title or topic_id, "prompt": prompt})
        if not cleaned:
            raise ValueError("add at least one topic with a prompt")
        compare["topics"] = cleaned
    if "topics" not in compare:
        compare["topics"] = list(DEFAULT_TOPICS)
    if "model" not in compare:
        compare["model"] = "sonnet-5.5"
    raw["compare"] = compare
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return CompareConfig.model_validate(compare).model_dump()


def write_default_config(path: Path | None = None) -> Path:
    path = path or default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path
    sample = Settings()
    scan_dump = sample.scan.model_dump()
    for key in ("skills", "prompts", "memories", "projects", "scope"):
        if not scan_dump.get(key):
            scan_dump.pop(key, None)
    if not scan_dump.get("spots"):
        scan_dump.pop("spots", None)
    payload = {
        "data_dir": sample.data_dir,
        "bind": sample.bind,
        "port": sample.port,
        "judge": sample.judge.model_dump(),
        "models": sample.models.model_dump(),
        "scan": scan_dump,
        "bench": sample.bench.model_dump(),
        "compare": sample.compare.model_dump(),
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False))
    return path
