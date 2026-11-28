"""Weekly job: refresh rule packs, rescan, re-audit."""

from __future__ import annotations

from prompt_doctor import service
from prompt_doctor.config import load_settings, write_default_config


def main() -> None:
    write_default_config()
    settings = load_settings()
    ingest = service.run_ingest(settings, use_network=True)
    scan = service.upsert_scan(settings)
    audit = service.run_audit(settings, force=False)
    print(
        f"ingest pack={ingest['pack_id']} rules={ingest['rule_count']} "
        f"scan={scan['count']} audited={audit['audited']} errors={len(audit['errors'])}"
    )


if __name__ == "__main__":
    main()
