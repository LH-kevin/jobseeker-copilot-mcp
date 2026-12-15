"""SQLite access layer: connection pragmas, migrations and transactions.

Concurrency model (see architecture doc §8.2):
- WAL journal mode, foreign_keys=ON, busy_timeout, short transactions.
- Writes use BEGIN IMMEDIATE so concurrent MCP processes queue instead of
  interleaving reads and writes.
- Schema migrations run inside an exclusive IMMEDIATE transaction, which acts
  as the migration mutex across processes.
- Lock/busy failures are surfaced as WORKSPACE_BUSY; uniqueness conflicts as
  CONFLICT. Nothing is silently overwritten.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from .errors import CONFLICT, WORKSPACE_BUSY, McpToolError

SCHEMA_VERSION = 3
BUSY_TIMEOUT_MS = 5000

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE candidate_profile (
            profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
            version INTEGER NOT NULL,
            content_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE profile_versions (
            version INTEGER PRIMARY KEY,
            content_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE evidence (
            evidence_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_url TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL,
            verified_status TEXT NOT NULL,
            related_type TEXT NOT NULL DEFAULT '',
            related_id TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_evidence_related ON evidence(related_type, related_id);
        CREATE INDEX idx_evidence_observed ON evidence(observed_at);

        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            title TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            posted_date TEXT NOT NULL DEFAULT '',
            salary_text TEXT NOT NULL DEFAULT '',
            jd_snapshot TEXT NOT NULL DEFAULT '',
            verification_status TEXT NOT NULL DEFAULT '待核验',
            verified_at TEXT NOT NULL DEFAULT '',
            risk_level TEXT NOT NULL DEFAULT '未知',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_jobs_company ON jobs(company);

        CREATE TABLE job_assessments (
            assessment_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
            verdict TEXT NOT NULL,
            summary TEXT NOT NULL,
            matched_evidence_json TEXT NOT NULL DEFAULT '[]',
            gaps_json TEXT NOT NULL DEFAULT '[]',
            risks_json TEXT NOT NULL DEFAULT '[]',
            next_steps_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_assessments_job ON job_assessments(job_id);

        CREATE TABLE applications (
            application_id TEXT PRIMARY KEY,
            job_id TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
            company TEXT NOT NULL,
            role TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            posted_date TEXT NOT NULL DEFAULT '',
            salary_range TEXT NOT NULL DEFAULT '',
            salary_basis TEXT NOT NULL DEFAULT '',
            match_level TEXT NOT NULL DEFAULT '',
            risk_level TEXT NOT NULL DEFAULT '',
            applied_date TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '待投递',
            contact TEXT NOT NULL DEFAULT '',
            interview_round TEXT NOT NULL DEFAULT '',
            last_update TEXT NOT NULL,
            next_action TEXT NOT NULL DEFAULT '',
            next_follow_up_date TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_applications_status ON applications(status);
        CREATE INDEX idx_applications_company ON applications(company, role);

        CREATE TABLE application_events (
            event_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_app_events_app ON application_events(application_id, occurred_at);

        CREATE TABLE audit_events (
            event_id TEXT PRIMARY KEY,
            object_type TEXT NOT NULL,
            object_id TEXT NOT NULL,
            action TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT 'mcp',
            occurred_at TEXT NOT NULL,
            change_summary TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX idx_audit_object ON audit_events(object_type, object_id);

        CREATE TABLE idempotency_keys (
            tool_name TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (tool_name, idempotency_key)
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE resume_versions (
            resume_id TEXT PRIMARY KEY,
            job_id TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            version INTEGER NOT NULL,
            content_format TEXT NOT NULL DEFAULT 'markdown',
            content TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            linked_experiences_json TEXT NOT NULL DEFAULT '[]',
            linked_evidence_json TEXT NOT NULL DEFAULT '[]',
            artifact_path TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL,
            char_count INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            confirmed_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_resumes_job ON resume_versions(job_id);
        CREATE INDEX idx_resumes_title ON resume_versions(title, version);
        CREATE INDEX idx_resumes_created ON resume_versions(created_at);

        ALTER TABLE applications ADD COLUMN resume_id TEXT REFERENCES resume_versions(resume_id) ON DELETE SET NULL;
        CREATE INDEX idx_applications_resume ON applications(resume_id);
        """,
    ),
    (
        3,
        """
        CREATE TABLE interview_sessions (
            session_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
            round TEXT NOT NULL,
            scheduled_date TEXT NOT NULL DEFAULT '',
            interview_format TEXT NOT NULL DEFAULT '',
            interviewer TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '准备中',
            outcome TEXT NOT NULL DEFAULT '待定',
            questions_json TEXT NOT NULL DEFAULT '[]',
            prep_notes TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_interview_app ON interview_sessions(application_id);
        CREATE INDEX idx_interview_date ON interview_sessions(scheduled_date);

        CREATE TABLE interview_reviews (
            review_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL UNIQUE REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
            summary TEXT NOT NULL DEFAULT '',
            strengths_json TEXT NOT NULL DEFAULT '[]',
            evidence_gaps_json TEXT NOT NULL DEFAULT '[]',
            knowledge_gaps_json TEXT NOT NULL DEFAULT '[]',
            structure_issues_json TEXT NOT NULL DEFAULT '[]',
            company_insights_json TEXT NOT NULL DEFAULT '[]',
            hr_followups_json TEXT NOT NULL DEFAULT '[]',
            next_actions_json TEXT NOT NULL DEFAULT '[]',
            practice_questions_json TEXT NOT NULL DEFAULT '[]',
            follow_up_date TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE assignments (
            task_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            requirements TEXT NOT NULL DEFAULT '',
            rules TEXT NOT NULL DEFAULT '',
            deadline TEXT NOT NULL DEFAULT '',
            estimated_hours TEXT NOT NULL DEFAULT '',
            deliverables_json TEXT NOT NULL DEFAULT '[]',
            ip_risks_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT '待评估',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_assignments_app ON assignments(application_id);
        CREATE INDEX idx_assignments_status ON assignments(status);

        CREATE TABLE offers (
            offer_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
            contract_entity TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT '待核实',
            base_monthly REAL,
            fixed_months REAL NOT NULL DEFAULT 12,
            probation_monthly REAL,
            probation_months REAL NOT NULL DEFAULT 0,
            bonus_conservative REAL NOT NULL DEFAULT 0,
            bonus_neutral REAL NOT NULL DEFAULT 0,
            bonus_optimistic REAL NOT NULL DEFAULT 0,
            equity_text TEXT NOT NULL DEFAULT '',
            social_insurance TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            work_hours TEXT NOT NULL DEFAULT '',
            role_duties TEXT NOT NULL DEFAULT '',
            reporting TEXT NOT NULL DEFAULT '',
            growth TEXT NOT NULL DEFAULT '',
            restrictive_clauses TEXT NOT NULL DEFAULT '',
            risks TEXT NOT NULL DEFAULT '',
            pending_confirmations_json TEXT NOT NULL DEFAULT '[]',
            received_date TEXT NOT NULL DEFAULT '',
            reply_deadline TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '已收到',
            analysis_summary TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_offers_app ON offers(application_id);
        CREATE INDEX idx_offers_status ON offers(status);

        CREATE TABLE risk_records (
            risk_id TEXT PRIMARY KEY,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL DEFAULT '',
            signal TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            level TEXT NOT NULL DEFAULT '未知',
            verification_status TEXT NOT NULL DEFAULT '待核查',
            disposal_status TEXT NOT NULL DEFAULT '未处理',
            resolution TEXT NOT NULL DEFAULT '',
            resolved_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_risks_target ON risk_records(target_type, target_id);
        CREATE INDEX idx_risks_disposal ON risk_records(disposal_status);
        """,
    ),
]


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
    conn.execute("PRAGMA synchronous=NORMAL")


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a connection in autocommit mode; callers manage transactions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,
        detect_types=0,
    )
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn)
    return conn


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE transaction with friendly busy/conflict errors."""
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            raise McpToolError(
                WORKSPACE_BUSY,
                "工作区正被另一个进程写入，请稍后重试；本次操作未生效。",
            ) from exc
        raise
    try:
        yield conn
        conn.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise McpToolError(CONFLICT, "写入与现有记录冲突，未覆盖已有数据。") from exc
    except sqlite3.OperationalError as exc:
        conn.execute("ROLLBACK")
        if _is_busy(exc):
            raise McpToolError(
                WORKSPACE_BUSY,
                "工作区正被另一个进程写入，请稍后重试；本次操作未生效。",
            ) from exc
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise


def current_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row["v"]) if row and row["v"] is not None else 0


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations under a single IMMEDIATE transaction.

    BEGIN IMMEDIATE is the cross-process mutex: a second process starting a
    migration at the same time waits, then sees the new schema version and
    applies nothing.
    """
    with write_transaction(conn):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        current = int(row["v"]) if row and row["v"] is not None else 0
        for version, script in MIGRATIONS:
            if version <= current:
                continue
            for statement in _split_statements(script):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
            current = version
    return current


def _split_statements(script: str) -> list[str]:
    """Split a migration script on semicolons outside of literals."""
    statements: list[str] = []
    buffer: list[str] = []
    in_single = False
    for ch in script:
        if ch == "'":
            in_single = not in_single
            buffer.append(ch)
        elif ch == ";" and not in_single:
            stmt = "".join(buffer).strip()
            if stmt:
                statements.append(stmt)
            buffer = []
        else:
            buffer.append(ch)
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements
