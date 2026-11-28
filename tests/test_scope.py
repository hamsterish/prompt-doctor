from pathlib import Path

from fastapi.testclient import TestClient

from prompt_doctor import service
from prompt_doctor.browse import list_dir
from prompt_doctor.config import persist_scan_scope
from prompt_doctor.scan import in_scope, scoped_scan_roots
from prompt_doctor.server import create_app
from tests.conftest import make_settings


def test_in_scope_downward_and_upward(tmp_path: Path):
    repo = tmp_path / "Code" / "foo"
    repo.mkdir(parents=True)
    parent_prompt = tmp_path / "Code" / "CLAUDE.md"
    parent_prompt.write_text("voice")
    skill = repo / "SKILL.md"
    skill.write_text("x")
    sibling = tmp_path / "Code" / "bar" / "CLAUDE.md"
    sibling.parent.mkdir()
    sibling.write_text("other")
    assert in_scope(skill, repo) is True
    assert in_scope(parent_prompt, repo) is True
    assert in_scope(sibling, repo) is False
    assert in_scope(skill, [repo, tmp_path / "missing"]) is True


def test_scoped_scan_roots_union(tmp_path: Path):
    a = tmp_path / "one"
    b = tmp_path / "two"
    a.mkdir()
    b.mkdir()
    (tmp_path / "CLAUDE.md").write_text("up")
    roots = scoped_scan_roots([tmp_path], [a, b])
    assert a.resolve() in [p.resolve() for p in roots]
    assert b.resolve() in [p.resolve() for p in roots]
    assert (tmp_path / "CLAUDE.md").resolve() in [p.resolve() for p in roots]


def test_list_dir_skips_files(tmp_path: Path):
    (tmp_path / "keep").mkdir()
    (tmp_path / "file.txt").write_text("x")
    listing = list_dir(str(tmp_path))
    assert listing["path"] == str(tmp_path.resolve())
    assert [e["name"] for e in listing["entries"]] == ["keep"]


def test_scope_roundtrip_and_inbox_filter(tmp_path: Path):
    left = tmp_path / "left" / "demo" / "SKILL.md"
    right = tmp_path / "right" / "demo" / "SKILL.md"
    left.parent.mkdir(parents=True)
    right.parent.mkdir(parents=True)
    left.write_text("# left\n")
    right.write_text("# right\n")
    settings = make_settings(tmp_path, skills=[str(tmp_path)])
    service.upsert_scan(settings)
    stats = service.stats(settings)
    assert stats["artifacts"]["skill"] == 2

    settings.scan.scope = [str((tmp_path / "left").resolve())]
    stats = service.stats(settings)
    assert stats["artifacts"]["skill"] == 1
    needing = service.artifacts_needing_audit(settings, force=True)
    assert all("/left/" in item["path"] for item in needing)

    persisted = persist_scan_scope(
        [str(tmp_path / "left"), str(tmp_path / "right")],
        config_path=settings.config_file_path(),
    )
    assert len(persisted) == 2
    settings.scan.scope = persisted
    assert service.stats(settings)["artifacts"]["skill"] == 2


def test_settings_scope_api(tmp_path: Path):
    folder = tmp_path / "repo"
    folder.mkdir()
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))
    got = client.get("/api/settings").json()
    assert got["scope"] == []
    assert "roots" in got
    assert "spots" in got
    assert "scan_paths" in got
    put = client.put("/api/settings/scope", json={"paths": [str(folder)]})
    assert put.status_code == 200
    assert put.json()["scope"] == [str(folder.resolve())]
    assert str(folder.resolve()) in put.json()["scan_paths"]
    assert settings.scan.scope == [str(folder.resolve())]
    listing = client.get("/api/browse", params={"path": str(tmp_path)}).json()
    assert listing["path"] == str(tmp_path.resolve())
    assert any(e["name"] == "repo" for e in listing["entries"])
    page = client.get("/")
    assert 'id="scope-browse"' in page.text
    assert 'id="spots-table"' in page.text
    assert "Limit to folder" in page.text
    assert 'id="picker"' in page.text
    assert 'id="inbox-list"' in page.text
    clear = client.put("/api/settings/scope", json={"paths": []})
    assert clear.json()["scope"] == []
    bad = client.put("/api/settings/scope", json={"paths": [str(tmp_path / "nope")]})
    assert bad.status_code == 400
