from __future__ import annotations

import pytest

from jobseeker_mcp.workspace import Workspace


@pytest.fixture()
def ws(tmp_path):
    workspace = Workspace(tmp_path / "JobSeekerCopilotData")
    workspace.initialize()
    return workspace
