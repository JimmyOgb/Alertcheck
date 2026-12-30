"""Shift reconciliation report and immutable Sprite checkpoint closeout."""

from __future__ import annotations

import sqlite3
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app import ledger
from app.config import Settings
from app.matcher import parse_paid_at
from app.money import kobo_to_ngn_str

CheckpointFn = Callable[[str], dict[str, Any]]


def default_checkpoint_fn(settings: Settings) -> CheckpointFn:
    def _create_checkpoint(cp_id: str) -> dict[str, Any]:
        if not settings.sprite_env_bin:
            return {
                "id": cp_id,
                "status": "unavailable",
                "output": "sprite-env binary not found in this environment",
            }
        try:
            proc = subprocess.run(
                [settings.sprite_env_bin, "checkpoint", "create", cp_id],
                capture_output=True,
                text=True,
                timeout=120,
            )
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:500]
            if proc.returncode == 0:
                return {"id": cp_id, "status": "created", "output": combined}
            return {
                "id": cp_id,
                "status": "failed",
                "output": combined or f"exit code {proc.returncode}",
            }
        except Exception as exc:
            return {"id": cp_id, "status": "failed", "output": str(exc)[:500]}

    return _create_checkpoint


def build_report(
    conn: sqlite3.Connection,
    paystack: Any,
    wat_date: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    target_date = wat_date or ledger.today_wat_str(now_utc)
    start_z, end_z = ledger.wat_day_to_utc_bounds(target_date)
    start_dt = parse_paid_at(start_z)
    end_dt = parse_paid_at(end_z)
    assert start_dt is not None and end_dt is not None

    # Fetch Paystack transactions for the WAT day (up to 5 pages of 100)
    ps_txs: list[dict[str, Any]] = []
    for page in range(1, 6):
        batch = paystack.list_transactions(
            page=page,
            per_page=100,
            extra_params={"from": start_z, "to": end_z},
        )
        if not batch:
            break
        ps_txs.extend(batch)
        if len(batch) < 100:
            break

    day_paystack_success: list[dict[str, Any]] = []
    domain = "unknown"
    for tx in ps_txs:
        d = str(tx.get("domain") or "").strip().lower()
        if domain == "unknown" and d in ("test", "live"):
            domain = d
        if tx.get("status") != "success":
            continue
        if str(tx.get("currency") or "").upper() != "NGN":
            continue
        paid_dt = parse_paid_at(tx.get("paid_at"))
        if paid_dt is None or not (start_dt <= paid_dt < end_dt):
            continue
        if tx.get("reference"):
            day_paystack_success.append(tx)

    if domain == "unknown":
        domain = paystack.current_domain()

    day_sales = ledger.sales_for_day(conn, wat_date=target_date, limit=500)
    claimed_sales = day_sales["claimed_sales"]
    attempts = day_sales["attempts"]

    # Check which Paystack success refs from this WAT day are claimed anywhere in ledger
    day_ps_refs = {str(tx["reference"]) for tx in day_paystack_success}
    claimed_map = ledger.claimed_refs(conn, day_ps_refs)

    unclaimed_paystack: list[dict[str, Any]] = []
    for tx in day_paystack_success:
        ref = str(tx["reference"])
        if ref not in claimed_map:
            amt = tx.get("amount")
            unclaimed_paystack.append(
                {
                    "reference": ref,
                    "amount_ngn": kobo_to_ngn_str(int(amt)) if isinstance(amt, int) else str(amt),
                    "paid_at": tx.get("paid_at"),
                    "channel": tx.get("channel"),
                }
            )

    attempts_by_verdict: dict[str, int] = {}
    blocked_replay = 0
    blocked_unpaid = 0
    not_confirmed = 0
    prompt_injection = 0

    for a in attempts:
        v = str(a.get("verdict") or "UNKNOWN")
        attempts_by_verdict[v] = attempts_by_verdict.get(v, 0) + 1
        if v == "ALREADY USED":
            blocked_replay += 1
        elif v == "NOT PAID":
            blocked_unpaid += 1
        elif v == "NOT CONFIRMED":
            not_confirmed += 1
        if a.get("prompt_injection_detected"):
            prompt_injection += 1

    verified_count = len(claimed_sales)
    verified_total_kobo = sum(int(s.get("amount_kobo") or 0) for s in claimed_sales)

    return {
        "date": target_date,
        "generated_at": ledger.utc_now_iso(now_utc),
        "paystack_domain": domain,
        "verified_count": verified_count,
        "verified_total_kobo": verified_total_kobo,
        "verified_total_ngn": kobo_to_ngn_str(verified_total_kobo),
        "blocked_replay_count": blocked_replay,
        "blocked_unpaid_count": blocked_unpaid,
        "not_confirmed_count": not_confirmed,
        "prompt_injection_count": prompt_injection,
        "unclaimed_paystack_count": len(unclaimed_paystack),
        "unclaimed_paystack": unclaimed_paystack,
        "claimed_sales": claimed_sales,
        "attempts": attempts,
        "attempts_by_verdict": attempts_by_verdict,
    }


def _latest_created_checkpoint(conn: sqlite3.Connection) -> tuple[dict[str, Any], datetime] | None:
    for row in ledger.list_shift_reports(conn, limit=15):
        cp = row.get("checkpoint")
        if isinstance(cp, dict) and cp.get("status") == "created" and cp.get("id"):
            closed_dt = parse_paid_at(row.get("closed_at"))
            if closed_dt is not None:
                return cp, closed_dt
    return None


def close_shift(
    conn: sqlite3.Connection,
    paystack: Any,
    wat_date: str | None = None,
    checkpoint_fn: CheckpointFn | None = None,
    now: datetime | None = None,
    checkpoint_cooldown_seconds: int = 0,
) -> dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    report = build_report(conn, paystack, wat_date=wat_date, now=now_utc)
    target_date = report["date"]
    closed_at = ledger.utc_now_iso(now_utc)

    # Flush SQLite WAL to main DB before snapshotting filesystem
    ledger.wal_checkpoint(conn)

    cp_id = f"shift-{target_date}-{now_utc.strftime('%H%M%S')}"
    cp_result: dict[str, Any] | None = None

    if (
        checkpoint_fn is not None
        and checkpoint_cooldown_seconds > 0
        and str(report.get("paystack_domain") or "").lower() == "test"
    ):
        prev = _latest_created_checkpoint(conn)
        if prev is not None:
            prev_cp, prev_dt = prev
            elapsed = (now_utc - prev_dt).total_seconds()
            if 0 <= elapsed < checkpoint_cooldown_seconds:
                remaining = max(1, int(checkpoint_cooldown_seconds - elapsed))
                cp_result = {
                    "id": str(prev_cp["id"]),
                    "status": "cooldown",
                    "cooldown_seconds_remaining": remaining,
                    "output": (
                        f"Test Mode checkpoint cooldown active ({remaining}s remaining); "
                        f"reusing latest snapshot {prev_cp['id']}."
                    ),
                }

    if cp_result is None:
        if checkpoint_fn is not None:
            cp_result = checkpoint_fn(cp_id)
        else:
            cp_result = {
                "id": cp_id,
                "status": "skipped",
                "output": "checkpoint skipped by caller",
            }

    report_with_cp = dict(report)
    report_with_cp["closed_at"] = closed_at
    report_with_cp["checkpoint"] = cp_result

    row = ledger.insert_shift_report(
        conn,
        shift_date=target_date,
        closed_at=closed_at,
        verified_count=report["verified_count"],
        verified_total_kobo=report["verified_total_kobo"],
        blocked_replay_count=report["blocked_replay_count"],
        blocked_unpaid_count=report["blocked_unpaid_count"],
        not_confirmed_count=report["not_confirmed_count"],
        prompt_injection_count=report["prompt_injection_count"],
        unclaimed_paystack_count=report["unclaimed_paystack_count"],
        report_dict=report_with_cp,
    )
    ledger.wal_checkpoint(conn)

    return {
        "id": row["id"],
        "shift_date": row["shift_date"],
        "closed_at": row["closed_at"],
        "checkpoint": cp_result,
        "report": report_with_cp,
    }
