from prompt_doctor.config import JudgeConfig, ModelsConfig, ScanConfig, Settings


# Fixed, so a new default does not change what the fake findings below are tagged with.
TEST_MODELS = ["fable-5", "opus-5", "sonnet-5", "grok-4.6", "haiku-4.5"]


def make_settings(tmp_path, **scan_roots):
    data = tmp_path / "data"
    scan = ScanConfig(
        skills=scan_roots.get("skills", []),
        prompts=scan_roots.get("prompts", []),
        memories=scan_roots.get("memories", []),
        projects=scan_roots.get("projects", []),
        spots=scan_roots.get("spots", []),
        excludes=["**/node_modules/**", "**/.git/**"],
    )
    return Settings(
        data_dir=str(data),
        scan=scan,
        judge=JudgeConfig(),
        models=ModelsConfig(enabled=list(TEST_MODELS)),
        config_path=str(tmp_path / "config.yaml"),
    )
