"""Workspace lifecycle: directories, database bootstrap, backup, transactions.

Workspace layout (architecture doc §5.1):

    JobSeekerCopilotData/
      database/jobseeker.sqlite3
      artifacts/{resumes,interviews,assignments,offers}/
      imports/
      exports/
      backups/
      workspace.json
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from . import __version__
from .config import workspace_warnings
from .db import SCHEMA_VERSION, connect, current_version, migrate, write_transaction
from .errors import NOT_FOUND, VALIDATION_ERROR, WORKSPACE_NOT_INITIALIZED, McpToolError
from .schemas import empty_profile
from .util import new_id, utc_now

APP_NAME = "jobseeker-copilot-mcp"
WORKSPACE_META = "workspace.json"


class Workspace:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.database_dir = self.path / "database"
        self.db_path = self.database_dir / "jobseeker.sqlite3"
        self.artifacts_dir = self.path / "artifacts"
        self.imports_dir = self.path / "imports"
        self.exports_dir = self.path / "exports"
        self.backups_dir = self.path / "backups"
        self.meta_path = self.path / WORKSPACE_META

    # -- lifecycle ---------------------------------------------------------

    def is_initialized(self) -> bool:
        return self.db_path.exists()

    def _ensure_dirs(self) -> None:
        for directory in (
            self.database_dir,
            self.artifacts_dir / "resumes",
            self.artifacts_dir / "interviews",
            self.artifacts_dir / "assignments",
            self.artifacts_dir / "offers",
            self.imports_dir,
            self.exports_dir,
            self.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def initialize(self) -> dict[str, Any]:
        created = not self.is_initialized()
        self._ensure_dirs()
        conn = connect(self.db_path)
        try:
            version = migrate(conn)
            with write_transaction(conn):
                row = conn.execute("SELECT version FROM candidate_profile WHERE profile_id = 1").fetchone()
                if row is None:
                    profile = empty_profile()
                    conn.execute(
                        "INSERT INTO candidate_profile(profile_id, version, content_json, updated_at) "
                        "VALUES (1, 1, ?, ?)",
                        (json.dumps(profile, ensure_ascii=False), utc_now()),
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO profile_versions(version, content_json, created_at, note) "
                        "VALUES (1, ?, ?, ?)",
                        (json.dumps(profile, ensure_ascii=False), utc_now(), "initial"),
                    )
                meta = self._read_meta()
                if not meta:
                    meta = {
                        "workspace_id": new_id("ws"),
                        "created_at": utc_now(),
                        "app_version": __version__,
                    }
                meta["schema_version"] = version
                self._write_meta(meta)
        finally:
            conn.close()
        result = self.status()
        result["created"] = created
        return result

    def require_initialized(self) -> None:
        if not self.is_initialized():
            raise McpToolError(
                WORKSPACE_NOT_INITIALIZED,
                "工作区尚未初始化。请先调用 workspace_initialize。",
            )

    # -- connections -------------------------------------------------------

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        self.require_initialized()
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def writer(self) -> Iterator[sqlite3.Connection]:
        self.require_initialized()
        conn = connect(self.db_path)
        try:
            with write_transaction(conn):
                yield conn
        finally:
            conn.close()

    # -- status / meta / backup -------------------------------------------

    def status(self) -> dict[str, Any]:
        if not self.is_initialized():
            return {
                "initialized": False,
                "workspace_path": str(self.path),
                "hint": "调用 workspace_initialize 创建工作区（不会覆盖已有数据）。",
                "warnings": workspace_warnings(self.path),
            }
        conn = connect(self.db_path)
        try:
            version = current_version(conn)
            counts = {
                "evidence": _count(conn, "evidence"),
                "jobs": _count(conn, "jobs"),
                "job_assessments": _count(conn, "job_assessments"),
                "resume_versions": _count(conn, "resume_versions"),
                "applications": _count(conn, "applications"),
                "application_events": _count(conn, "application_events"),
                "interview_sessions": _count(conn, "interview_sessions"),
                "interview_reviews": _count(conn, "interview_reviews"),
                "assignments": _count(conn, "assignments"),
                "offers": _count(conn, "offers"),
                "risk_records": _count(conn, "risk_records"),
            }
            profile_row = conn.execute("SELECT version, updated_at FROM candidate_profile WHERE profile_id = 1").fetchone()
            meta = self._read_meta()
            return {
                "initialized": True,
                "workspace_path": str(self.path),
                "workspace_id": meta.get("workspace_id", ""),
                "schema_version": version,
                "expected_schema_version": SCHEMA_VERSION,
                "app_version": __version__,
                "candidate_profile_version": int(profile_row["version"]) if profile_row else 0,
                "candidate_profile_updated_at": profile_row["updated_at"] if profile_row else "",
                "counts": counts,
                "db_size_bytes": self.db_path.stat().st_size if self.db_path.exists() else 0,
                "warnings": workspace_warnings(self.path),
            }
        finally:
            conn.close()

    def backup(self) -> dict[str, Any]:
        self.require_initialized()
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = utc_now().replace(":", "").replace("-", "").replace("+0000", "Z")
        target = self.backups_dir / f"jobseeker-{stamp}.sqlite3"
        suffix = 1
        while target.exists():
            target = self.backups_dir / f"jobseeker-{stamp}-{suffix}.sqlite3"
            suffix += 1
        src = connect(self.db_path)
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return {
            "backup_path": str(target.relative_to(self.path)).replace("\\", "/"),
            "size_bytes": target.stat().st_size,
            "created_at": utc_now(),
        }

    def resolve_workspace_file(self, relative_path: str, *, must_exist: bool = True) -> Path:
        """Resolve a path confined to imports/ or exports/.

        Tools never accept arbitrary filesystem paths; only workspace-relative
        paths under imports/ or exports/ are allowed.
        """
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise McpToolError(VALIDATION_ERROR, "文件路径为空。")
        candidate = (self.path / relative_path).resolve()
        allowed_roots = [self.imports_dir.resolve(), self.exports_dir.resolve()]
        if not any(candidate == root or root in candidate.parents for root in allowed_roots):
            raise McpToolError(
                VALIDATION_ERROR,
                "只允许访问工作区 imports/ 或 exports/ 下的文件。",
            )
        if must_exist and not candidate.exists():
            raise McpToolError(NOT_FOUND, "工作区内未找到该文件。")
        return candidate

    # -- meta helpers ------------------------------------------------------

    def _read_meta(self) -> dict[str, Any]:
        if not self.meta_path.exists():
            return {}
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        self.meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _count(conn: sqlite3.Connection, table: str) -> int:
    try:
        row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row["c"]) if row else 0
