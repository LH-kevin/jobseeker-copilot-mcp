"""Workspace path resolution and defaults.

The workspace is always chosen by the user (via ``--workspace`` or the
``JOBSEEKER_MCP_WORKSPACE`` environment variable). When neither is set we
suggest a per-user local path, but never assume a network drive or a live
cloud-sync folder.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_WORKSPACE = "JOBSEEKER_MCP_WORKSPACE"
APP_DIR_NAME = "JobSeekerCopilot"
WORKSPACE_DIR_NAME = "JobSeekerCopilotData"

# Directory names that usually indicate a network drive / live sync folder.
_DISCOURAGED_MARKERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud drive", "iclouddrive", "坚果云", "nutstore")


def default_workspace_path() -> Path:
    override = os.environ.get(ENV_WORKSPACE, "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / APP_DIR_NAME / WORKSPACE_DIR_NAME
    return Path.home() / ".local" / "share" / APP_DIR_NAME / WORKSPACE_DIR_NAME


def resolve_workspace(path: str | Path | None = None) -> Path:
    if path is not None and str(path).strip():
        return Path(path).expanduser().resolve()
    return default_workspace_path().resolve()


def workspace_warnings(path: Path) -> list[str]:
    """Return non-fatal warnings for unsupported workspace locations."""
    warnings: list[str] = []
    lowered = str(path).lower()
    for marker in _DISCOURAGED_MARKERS:
        if marker in lowered:
            warnings.append(
                "工作区路径看起来位于云同步目录，SQLite 并发写入可能产生冲突；建议改用本机非同步目录。"
            )
            break
    if str(path).startswith("\\\\"):
        warnings.append("工作区路径位于 UNC 网络路径，不受支持；请使用本机文件系统。")
    return warnings
