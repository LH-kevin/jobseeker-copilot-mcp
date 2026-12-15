from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from jobseeker_mcp import services
from jobseeker_mcp.workspace import Workspace


def test_concurrent_writers_do_not_lose_rows(tmp_path):
    ws = Workspace(tmp_path / "concurrent")
    ws.initialize()

    def worker(index: int) -> str:
        return services.add_evidence(ws, title=f"evidence-{index}")["evidence_id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(worker, range(40)))

    assert len(set(ids)) == 40
    assert services.search_evidence(ws, limit=100)["count"] == 40


def test_two_workspace_instances_share_one_database(tmp_path):
    path = tmp_path / "shared"
    first = Workspace(path)
    first.initialize()
    second = Workspace(path)
    second.require_initialized()
    second.initialize()  # must not reset data

    services.update_candidate_profile(first, {"targets": {"roles": "Agent 工程师"}})
    assert services.get_candidate_profile(second)["profile"]["targets"]["roles"] == "Agent 工程师"
