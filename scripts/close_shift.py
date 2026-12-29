#!/usr/bin/env python3
"""Close the AlertCheck shift, reconcile against live Paystack, and snapshot a Sprite checkpoint."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402

from app import gateway, ledger, shift  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.paystack import PaystackClient, PaystackUnavailable  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile and close AlertCheck shift.")
    parser.add_argument("--date", default=None, help="WAT date YYYY-MM-DD (default: today WAT)")
    parser.add_argument("--no-checkpoint", action="store_true", help="Skip sprite-env checkpoint create")
    args = parser.parse_args()

    settings = load_settings()
    http_client = httpx.Client(timeout=10.0)
    paystack = PaystackClient(lambda: gateway.discover(http_client, settings).get("paystack"))
    cp_fn = None if args.no_checkpoint else shift.default_checkpoint_fn(settings)

    try:
        with ledger.db_conn(settings.db_path) as conn:
            ledger.init_db(conn)
            result = shift.close_shift(
                conn,
                paystack,
                wat_date=args.date,
                checkpoint_fn=cp_fn,
            )
    except PaystackUnavailable as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 2
    finally:
        paystack.close()
        http_client.close()

    print(json.dumps({"ok": True, **result}, indent=2))
    cp_status = (result.get("checkpoint") or {}).get("status")
    if not args.no_checkpoint and cp_status == "failed":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
