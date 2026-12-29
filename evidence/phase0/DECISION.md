# Phase 0 Gate Decision (`REQUIRE_REFERENCE_FOR_PAID`) & Environment Baseline

- **Date:** 2026-12-29
- **Sprite:** `alertcheck` (`ogba-james`)
- **Evidence:** [`summary.json`](summary.json), [`sender_fields.json`](sender_fields.json), [`storage_check.json`](storage_check.json), [`python_deps.json`](python_deps.json)

## 1. `REQUIRE_REFERENCE_FOR_PAID` Decision

- **Current Setting:** `REQUIRE_REFERENCE_FOR_PAID = True` (**provisional, fail-closed**)
- **Basis:** Live `GET /transaction?perPage=20&page=1` returned HTTP `200` with `data: []` (`meta.total: 0`), and the reference supplied in the spec was still the placeholder `[PASTE_YOUR_PAYSTACK_TEST_REF_HERE]`. Because 0 Paystack transactions were available to inspect, zero payer identifier fields (`customer.email`, `customer.first_name`/`last_name`, `authorization.account_name`, `authorization.sender_name`) and zero `data.domain` values could be empirically verified.
- **How to Re-evaluate:** Complete at least one real Paystack Test Mode payment (e.g., ₦5,000 via a Paystack Test Payment Page / Checkout link), then re-run:
  ```bash
  bash ~/alertcheck/scripts/phase0_probe.sh <PAYSTACK_TEST_REF>
  ```
  Inspect the updated `sender_fields.json` and update this decision before building the matcher in Milestone 2.
- **Important Caveat (Checkout Email vs. Bank Account Holder):** Even if future Test Mode transactions populate `customer.email`, note that `customer.email` is the email address entered on Paystack checkout, **not** necessarily the bank account holder name printed on a forwarded bank SMS/WhatsApp alert. Forwarded name/email is a secondary clue; a verified Paystack reference remains the strongest check.

## 2. Locked Runtime & Infrastructure Findings

- **SQLite Persistent Path:** `/home/sprite/data/alertcheck.db`
  - `/data` does not exist on the Sprite (`slash_data_exists: false`, `slash_data_writable: false`).
  - `/home/sprite/data` is writable (`home_data_writable: true`), `PRAGMA journal_mode=WAL` returned `"wal"`, and create/insert/select roundtrip succeeded.
- **LLM Model (via Sprites Gemini Connector):** `gemini-3.5-flash-lite`
  - Endpoint pattern: `{GEMINI_URL}/v1beta/models/gemini-3.5-flash-lite:generateContent`
  - Verified HTTP `200` with `responseMimeType: "application/json"`.
  - (`gemini-2.5-flash` returned HTTP `404` as retired for new keys.)
- **Python Environment & Dependencies (to install in Milestone 2):**
  - Runtime: Python `3.14.8` (`/usr/local/share/mise/installs/python/3.14.8/bin/python3`)
  - Package managers available: `/usr/local/bin/uv` and `pip 26.2.1`
  - Currently missing (install via `uv`/`pip` in Milestone 2): `fastapi`, `uvicorn`, `httpx`, `pytest`
