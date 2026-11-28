from prompt_doctor.config import JudgeConfig, ScanConfig, Settings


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
        config_path=str(tmp_path / "config.yaml"),
    )
