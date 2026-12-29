# Phase 0 Gate Decision (`REQUIRE_REFERENCE_FOR_PAID`) & Environment Baseline

- **Date:** 2026-12-29 (`2026-12-29T06:32:12Z`)
- **Sprite:** `alertcheck` (`ogba-james`)
- **Live Test Transaction Verified:** `T843408259044881` (`amount: 500000` kobo / `₦5,000.00`, `currency: "NGN"`, `status: "success"`, `domain: "test"`, `channel: "bank_transfer"`, `paid_at: "2026-12-29T06:25:01.000Z"`)
- **Evidence:** [`summary.json`](summary.json), [`sender_fields.json`](sender_fields.json), [`transaction_verify_sanitized.json`](transaction_verify_sanitized.json), [`storage_check.json`](storage_check.json), [`python_deps.json`](python_deps.json)

## 1. `REQUIRE_REFERENCE_FOR_PAID` Decision

- **Final Setting:** `REQUIRE_REFERENCE_FOR_PAID = False` (env-overridable via `REQUIRE_REFERENCE_FOR_PAID=true`)
- **Empirical Basis (`sender_fields.json`):**
  - Live `GET /transaction?perPage=20&page=1` (`bank_transfer` success transaction `T843408259044881`) populates:
    - `customer.email`: **present** (`a***@example.com`)
    - `customer.first_name`: **present** (`Ada`)
    - `customer.last_name`: **present** (`Obi`, 2 name tokens)
    - `authorization.account_name`: `null`
    - `authorization.sender_name`: `null` in list response (`"TEST PAYER"` in `/transaction/verify/{ref}` Test Mode response)
    - `authorization.sender_bank`: `null`
  - Because `customer.email` and both `customer.first_name` + `customer.last_name` are populated on live Paystack Test Mode transactions, Path B (forwarded alert verification without reference) can enforce strict anti-piggyback matching (exact case-insensitive email match OR ≥2-token full-name match, with zero contradicting details).
- **Important Caveat (Checkout Identity vs. Bank Account Holder):** `customer.email`, `customer.first_name`, and `customer.last_name` are **Paystack checkout-entered identity fields**, not necessarily the bank account holder printed on a forwarded bank SMS/WhatsApp alert. Forwarded name/email is a secondary clue; a verified Paystack reference remains the strongest check. Operators who want reference-only enforcement can set `REQUIRE_REFERENCE_FOR_PAID=true`.

## 2. Locked Runtime & Infrastructure Findings

- **Observed Paystack Domain:** `data.domain == "test"`
- **SQLite Persistent Path:** `/home/sprite/data/alertcheck.db`
  - `/data` does not exist on the Sprite (`slash_data_exists: false`, `slash_data_writable: false`).
  - `/home/sprite/data` is writable (`home_data_writable: true`), `PRAGMA journal_mode=WAL` returned `"wal"`, and create/insert/select roundtrip succeeded.
- **LLM Model (via Sprites Gemini Connector):** `gemini-3.5-flash-lite`
  - Endpoint pattern: `{GEMINI_URL}/v1beta/models/gemini-3.5-flash-lite:generateContent`
  - Verified HTTP `200` with `responseMimeType: "application/json"`.
- **Python Environment & Dependencies (installed in Milestone 2):**
  - Runtime: Python `3.14.8` (`/usr/local/share/mise/installs/python/3.14.8/bin/python3`)
  - Package managers available: `/usr/local/bin/uv` and `pip 26.2.1`
  - Dependencies: `fastapi`, `uvicorn`, `httpx`, `pytest`
