"""SQLite WAL anti-replay ledger, persistent login throttle, and shift report storage."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

WAT = timezone(timedelta(hours=1))


def utc_now_iso(now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def today_wat_str(now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(WAT)
    return dt.strftime("%Y-%m-%d")


def connect(path: Path | str) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_conn(path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS claimed_sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            paystack_reference TEXT NOT NULL UNIQUE,
            amount_kobo INTEGER NOT NULL,
            currency TEXT NOT NULL,
            paystack_paid_at TEXT NOT NULL,
            channel TEXT,
            sender_display TEXT,
            paystack_domain TEXT NOT NULL,
            matched_by TEXT NOT NULL,
            claimed_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_claimed_sales_claimed_at
            ON claimed_sales (claimed_at);

        CREATE TABLE IF NOT EXISTS verification_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempted_at TEXT NOT NULL,
            expected_kobo INTEGER NOT NULL,
            verdict TEXT NOT NULL,
            reason TEXT NOT NULL,
            raw_alert_snippet TEXT,
            manual_reference TEXT,
            matched_reference TEXT,
            parser_mode TEXT NOT NULL,
            prompt_injection_detected INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_verification_attempts_attempted_at
            ON verification_attempts (attempted_at);

        CREATE TABLE IF NOT EXISTS shift_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_date TEXT NOT NULL,
            closed_at TEXT NOT NULL,
            verified_count INTEGER NOT NULL,
            verified_total_kobo INTEGER NOT NULL,
            blocked_replay_count INTEGER NOT NULL,
            blocked_unpaid_count INTEGER NOT NULL,
            not_confirmed_count INTEGER NOT NULL,
            prompt_injection_count INTEGER NOT NULL,
            unclaimed_paystack_count INTEGER NOT NULL,
            report_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS login_throttle (
            client_id TEXT PRIMARY KEY,
            failures INTEGER NOT NULL,
            locked_until REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        """
    )


def wal_checkpoint(conn: sqlite3.Connection) -> tuple[int, int, int] | None:
    row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
    return (int(row[0]), int(row[1]), int(row[2])) if row is not None else None


def journal_mode(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA journal_mode;").fetchone()
    return str(row[0]).lower() if row is not None else "unknown"


def get_claim(conn: sqlite3.Connection, paystack_reference: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM claimed_sales WHERE paystack_reference = ?",
        (paystack_reference,),
    ).fetchone()
    return dict(row) if row is not None else None


def claimed_refs(conn: sqlite3.Connection, refs: set[str]) -> dict[str, dict[str, Any]]:
    if not refs:
        return {}
    ref_list = list(refs)
    placeholders = ",".join("?" for _ in ref_list)
    rows = conn.execute(
        f"SELECT * FROM claimed_sales WHERE paystack_reference IN ({placeholders})",
        ref_list,
    ).fetchall()
    return {r["paystack_reference"]: dict(r) for r in rows}


def claim(
    conn: sqlite3.Connection,
    *,
    paystack_reference: str,
    amount_kobo: int,
    currency: str,
    paystack_paid_at: str,
    channel: str | None,
    sender_display: str | None,
    paystack_domain: str,
    matched_by: str,
    claimed_at: str | None = None,
) -> tuple[str, dict[str, Any]]:
    ts = claimed_at or utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            """
            INSERT INTO claimed_sales (
                paystack_reference, amount_kobo, currency, paystack_paid_at,
                channel, sender_display, paystack_domain, matched_by, claimed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                paystack_reference,
                amount_kobo,
                currency,
                paystack_paid_at,
                channel,
                sender_display,
                paystack_domain,
                matched_by,
                ts,
            ),
        )
        row_id = cur.lastrowid
        conn.execute("COMMIT")
        row = conn.execute("SELECT * FROM claimed_sales WHERE id = ?", (row_id,)).fetchone()
        return "claimed", dict(row)
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        existing = get_claim(conn, paystack_reference)
        assert existing is not None
        return "already", existing
    except Exception:
        conn.execute("ROLLBACK")
        raise


def log_attempt(
    conn: sqlite3.Connection,
    *,
    expected_kobo: int,
    verdict: str,
    reason: str,
    raw_alert_text: str | None,
    manual_reference: str | None,
    matched_reference: str | None,
    parser_mode: str,
    prompt_injection_detected: bool,
    attempted_at: str | None = None,
) -> int:
    ts = attempted_at or utc_now_iso()
    snippet = (raw_alert_text or "").strip()[:200] or None
    cur = conn.execute(
        """
        INSERT INTO verification_attempts (
            attempted_at, expected_kobo, verdict, reason, raw_alert_snippet,
            manual_reference, matched_reference, parser_mode, prompt_injection_detected
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ts,
            expected_kobo,
            verdict,
            reason,
            snippet,
            (manual_reference or "").strip() or None,
            (matched_reference or "").strip() or None,
            parser_mode,
            1 if prompt_injection_detected else 0,
        ),
    )
    return int(cur.lastrowid)


def wat_day_to_utc_bounds(wat_date: str) -> tuple[str, str]:
    day = datetime.strptime(wat_date, "%Y-%m-%d").replace(tzinfo=WAT)
    start_utc = day.astimezone(timezone.utc)
    end_utc = (day + timedelta(days=1)).astimezone(timezone.utc)
    return start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def sales_for_day(
    conn: sqlite3.Connection,
    wat_date: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    target_date = wat_date or today_wat_str()
    start_z, end_z = wat_day_to_utc_bounds(target_date)

    sales_rows = conn.execute(
        """
        SELECT * FROM claimed_sales
        WHERE claimed_at >= ? AND claimed_at < ?
        ORDER BY claimed_at DESC, id DESC
        LIMIT ?
        """,
        (start_z, end_z, limit),
    ).fetchall()

    attempt_rows = conn.execute(
        """
        SELECT * FROM verification_attempts
        WHERE attempted_at >= ? AND attempted_at < ?
        ORDER BY attempted_at DESC, id DESC
        LIMIT ?
        """,
        (start_z, end_z, limit),
    ).fetchall()

    return {
        "date": target_date,
        "claimed_sales": [dict(r) for r in sales_rows],
        "attempts": [dict(r) for r in attempt_rows],
    }


def insert_shift_report(
    conn: sqlite3.Connection,
    *,
    shift_date: str,
    closed_at: str,
    verified_count: int,
    verified_total_kobo: int,
    blocked_replay_count: int,
    blocked_unpaid_count: int,
    not_confirmed_count: int,
    prompt_injection_count: int,
    unclaimed_paystack_count: int,
    report_dict: dict[str, Any],
) -> dict[str, Any]:
    report_json = json.dumps(report_dict, ensure_ascii=False)
    cur = conn.execute(
        """
        INSERT INTO shift_reports (
            shift_date, closed_at, verified_count, verified_total_kobo,
            blocked_replay_count, blocked_unpaid_count, not_confirmed_count,
            prompt_injection_count, unclaimed_paystack_count, report_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            shift_date,
            closed_at,
            verified_count,
            verified_total_kobo,
            blocked_replay_count,
            blocked_unpaid_count,
            not_confirmed_count,
            prompt_injection_count,
            unclaimed_paystack_count,
            report_json,
        ),
    )
    row = conn.execute("SELECT * FROM shift_reports WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_shift_reports(conn: sqlite3.Connection, limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM shift_reports ORDER BY closed_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            parsed = json.loads(item["report_json"])
            item["checkpoint"] = parsed.get("checkpoint")
        except Exception:
            item["checkpoint"] = None
        out.append(item)
    return out


def counts(conn: sqlite3.Connection) -> dict[str, Any]:
    cs = int(conn.execute("SELECT COUNT(*) FROM claimed_sales").fetchone()[0])
    va = int(conn.execute("SELECT COUNT(*) FROM verification_attempts").fetchone()[0])
    sr = int(conn.execute("SELECT COUNT(*) FROM shift_reports").fetchone()[0])
    oldest_row = conn.execute("SELECT MIN(claimed_at) FROM claimed_sales").fetchone()
    oldest_claim_at = oldest_row[0] if oldest_row and oldest_row[0] else None

    latest_reports = list_shift_reports(conn, limit=1)
    latest_shift_report = latest_reports[0] if latest_reports else None

    return {
        "claimed_sales": cs,
        "verification_attempts": va,
        "shift_reports": sr,
        "oldest_claim_at": oldest_claim_at,
        "latest_shift_report": latest_shift_report,
    }
