from __future__ import annotations

from jobseeker_mcp.workspace import Workspace
from jobseeker_mcp import services


def test_status_before_initialize(tmp_path):
    ws = Workspace(tmp_path / "fresh")
    status = ws.status()
    assert status["initialized"] is False
    assert "workspace_initialize" in status["hint"]


def test_initialize_is_idempotent_and_preserves_data(tmp_path):
    ws = Workspace(tmp_path / "data")
    first = ws.initialize()
    assert first["created"] is True
    assert first["schema_version"] == 3
    assert (ws.path / "workspace.json").exists()
    assert (ws.path / "imports").is_dir()
    assert (ws.path / "exports").is_dir()
    assert (ws.path / "backups").is_dir()

    services.update_candidate_profile(ws, {"targets": {"roles": "AI 应用工程师"}})
    second = ws.initialize()
    assert second["created"] is False
    assert second["candidate_profile_version"] == 2
    profile = services.get_candidate_profile(ws)
    assert profile["profile"]["targets"]["roles"] == "AI 应用工程师"


def test_backup_creates_consistent_file(ws):
    services.add_evidence(ws, title="测试证据")
    info = ws.backup()
    path = ws.path / info["backup_path"]
    assert path.exists() and path.stat().st_size > 0
    assert info["backup_path"].startswith("backups/")


def test_resolve_workspace_file_rejects_escape(ws):
    import pytest
    from jobseeker_mcp.errors import McpToolError

    with pytest.raises(McpToolError) as exc:
        ws.resolve_workspace_file("../outside.txt", must_exist=False)
    assert exc.value.code == "VALIDATION_ERROR"

    inside = ws.resolve_workspace_file("imports/candidate-profile.md", must_exist=False)
    assert ws.imports_dir.resolve() in inside.parents
