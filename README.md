# AlertCheck — *"A fake screenshot can't fool it."*

- **Live Public URL:** [https://alertcheck-capjk.sprites.app](https://alertcheck-capjk.sprites.app)
- **Test Mode Demo PIN:** `118545` *(Test Mode only — displayed on the login card only while Paystack `data.domain == "test"`)*
- **Live Paystack Test Payment Page (make your own test transfer):** [https://paystack.shop/pay/stsrdlh9fa](https://paystack.shop/pay/stsrdlh9fa)

AlertCheck is a merchant payment verification agent running on a **Fly.io Sprite (Sprites 2)** for small businesses and shop attendants collecting payments via **Paystack** (Payment Pages, Pay with Transfer, or Dedicated Virtual Accounts). Attendants paste messy customer SMS/WhatsApp bank alerts without ever holding the merchant's Paystack dashboard login or secret key — **AI reads the untrusted text, while only deterministic Python code queries Paystack, checks the anti-replay SQLite ledger, and decides `PAID`.**

---

## Try It in 30 Seconds (Zero Mocks)

1. Open [https://alertcheck-capjk.sprites.app](https://alertcheck-capjk.sprites.app) *(first request after idle wakes the Sprite; see Honest Limits below)*.
2. Inspect the live **3-column security proof strip** on the landing page (`0` keys inside Sprite, `HTTP 403` blocked upstream write probe, `WAL` persistent ledger).
3. Click **Unlock Counter** (Test Mode Demo PIN `118545` is pre-filled when `data.domain == "test"`).
4. **Test fail-closed defenses in one tap** using the Test-Mode **Try it live** sample pills:
   - **Prompt injection** → `NOT CONFIRMED` + red prompt-injection banner (AI instructions ignored; explicit Paystack reference required).
   - **Wrong sender** → `NOT CONFIRMED` (payer contradicts Paystack).
   - **Amount only** → `NOT CONFIRMED` (amount + time alone never produce `PAID` — anti-piggyback).
   - **Replay `T843…`** → `ALREADY USED` with original `claimed_at` timestamp from the SQLite WAL ledger.
5. **See a live `PAID` → `ALREADY USED` cycle with your own payment:**
   - Open [https://paystack.shop/pay/stsrdlh9fa](https://paystack.shop/pay/stsrdlh9fa) and complete a ₦5,000 Paystack Test Mode bank transfer using your own first + last name.
   - Return to AlertCheck, set the window to **60m**, enter `5000`, paste `₦5,000 from <Your Name>`, and click **Check Payment** → **Green `PAID`**.
   - Click **Check Payment** again (or paste the Paystack reference) → **Red `ALREADY USED`**.
6. Open the **Shift Report** tab to see live Paystack reconciliation, unclaimed transfers, and immutable closed-shift snapshots.

---

## How It Works

```mermaid
flowchart LR
    Phone["Attendant Phone (375px UI / Desktop)"] -->|"PIN-gated HttpOnly session"| API["FastAPI on Fly.io Sprite (0.0.0.0:8080)"]
    API -->|"No auth header"| Gem["Sprites 2 Gemini Connector (gemini-3.5-flash-lite)"]
    Gem -->|"Untrusted JSON extract only"| Ground["Grounding + NFKD + Injection Gate (Python)"]
    API -->|"No auth header"| PS["Sprites 2 Paystack Connector (api.paystack.co)"]
    Ground --> Matcher["Deterministic 4-State Matcher (Python ONLY)"]
    PS -->|"List + Verify Enrichment (sender_name, last-3 digits)"| Matcher
    Matcher <-->|"Per-request WAL + BEGIN IMMEDIATE UNIQUE"| DB[("SQLite WAL Ledger (/home/sprite/data/alertcheck.db)")]
    Matcher -->|"PAID / NOT CONFIRMED / ALREADY USED / NOT PAID"| Phone
    Cron["Sprites Nightly Automation (22:00 Africa/Lagos)"] -->|"--wake + close_shift.py --no-checkpoint"| DB
    UI["Close Shift & Checkpoint (UI / CLI)"] -->|"wal_checkpoint + sprite-env checkpoint create"| CP["Immutable Sprite Filesystem Snapshot"]
```

### Strict Agent Boundary
- **What the LLM does:** Reads messy forwarded customer text inside `<alert>...</alert>` tags and extracts structured candidate fields (`claimed_amount_ngn`, `currency`, `sender_name`, `sender_email`, `possible_reference`, `prompt_injection_detected`).
- **What only deterministic Python code does:**
  1. Strips any non-schema keys (such as an injected `"verdict": "PAID"`).
  2. Grounds every extracted field against the normalized alert/hint text (discarding unverified AI hallucinations and surfacing them in the UI).
  3. Blocks the no-reference `PAID` path completely if prompt injection is detected (explicit Paystack reference required).
  4. Converts NGN to exact integer **kobo** using `decimal.Decimal` (zero floats).
  5. Enriches up to 5 recent `success` Paystack candidates via `GET /transaction/verify/{ref}` to inspect `authorization.sender_name` and the last 3 digits of `authorization.sender_bank_account_number`.
  6. Atomically locks each verified payment via `BEGIN IMMEDIATE` + `UNIQUE(paystack_reference)` in SQLite WAL.

---

## Fly.io Sprite-Native Features Used

| Sprite Capability | How AlertCheck Uses It (Load-Bearing) | Verification Receipt |
| --- | --- | --- |
| **Sprites 2 Connectors (Zero-Key)** | Dynamically discovers Paystack (`custom_api`) and Google Gemini (`gemini`) gateway URLs from `http://sprite.internal/v1/gateway/list`. Zero Paystack or Gemini API keys exist in the Sprite env, disk, or git. | [`SECURITY_PROBE.md`](SECURITY_PROBE.md), [`evidence/security/`](evidence/security/) |
| **Persistent Disk + SQLite WAL** | Anti-replay ledger (`claimed_sales`), audit log (`verification_attempts`), persistent PIN throttle (`login_throttle`), and `shift_reports` live at `/home/sprite/data/alertcheck.db` in WAL mode and survive Sprite suspend/wake. | [`evidence/m3/smoke_11_proof.json`](evidence/m3/smoke_11_proof.json) |
| **Managed Persistent `http` Service** | Registered via `sprite-env services create http --http-port 8080 --restart always` on `https://alertcheck-capjk.sprites.app`. | [`evidence/m3/public_checks.txt`](evidence/m3/public_checks.txt) |
| **Scheduled Sprite Automation** | `shift-close` cron (`0 22 * * * Africa/Lagos`, `--exec --after sleep_if_woken`) wakes the idle Sprite nightly to reconcile live Paystack transactions into `shift_reports`. | [`evidence/m3/automation.txt`](evidence/m3/automation.txt) |
| **Immutable Sprite Checkpoints** | Manual/API shift close (`POST /api/shift-report/close` and `scripts/close_shift.py`) flushes SQLite WAL and invokes `sprite-env checkpoint create` (e.g. `shift-2026-12-30-232031` created in ~1s with zero downtime). | [`evidence/m3/close_shift_manual.json`](evidence/m3/close_shift_manual.json) |
| **Auto-Suspend / On-Demand Wake** | Sprite suspends automatically when idle ($0 idle cost) and preserves SQLite state across wakes (`oldest_claim_at` predates `process_started_at` in `/api/proof`). | [`evidence/m3/public_checks.txt`](evidence/m3/public_checks.txt) |

---

## Security Model (Empirical Proof Only)

Full probe tables and request IDs are documented in [`SECURITY_PROBE.md`](SECURITY_PROBE.md) and [`evidence/`](evidence/).

- **Credential Isolation & Restricted-Key Scope:** **Zero-key credential isolation + Paystack restricted-key scope (writes rejected upstream with HTTP `403` by Paystack, not by the Sprites gateway).**
  - Sprite environment & dotfile leak scan: **`0`** matching env names, **`0`** Paystack key prefixes.
  - `POST /transaction/initialize`: **`403 Forbidden`** from Paystack (`"This restricted key is not permitted to perform this action"`).
  - Note: Even on a freshly minted `transactions:read`-only restricted key, Paystack upstream still returned `200` on `GET /balance` and `GET /customer?perPage=1`; we report this transparently rather than over-claiming.
- **S1 & S2 — Spoof-Resistant Persistent PIN Throttle:** Empirically verified `CLIENT_IP_SOURCE=xff-rightmost` ignores spoofed `X-Forwarded-For: 5.6.7.8` and `Fly-Client-IP: 1.2.3.4` headers and records the real client IP in SQLite `login_throttle`. Rotating `X-Forwarded-For` across 7 wrong PINs triggers `HTTP 429` (`scope: "client"`), alongside a 50-failure / 10-minute global ceiling (`scope: "global"`). Lockouts persist across restarts/suspends ([`evidence/m3/throttle_checks.txt`](evidence/m3/throttle_checks.txt)).
- **S3 — Concurrent Anti-Replay Safety:** Per-request SQLite WAL connections + `BEGIN IMMEDIATE` + `UNIQUE(paystack_reference)` verified under 10-thread ledger + 8-thread concurrent `/api/verify` stress tests (exactly 1 `PAID`, 7 `ALREADY USED`, 0 exceptions).
- **S4 — Prompt Injection Policy:** Any alert flagged as prompt injection (by Gemini or deterministic regex) is blocked from no-reference `PAID` confirmation — an explicit Paystack reference is mandatory.
- **S5 — Grounded Extraction:** Gemini-extracted `sender_name`, `sender_email`, `possible_reference`, and `claimed_amount_ngn` must appear in the normalized alert/hint text or are discarded and surfaced in `grounding_discards`.
- **S6 — Nigerian Name Normalization:** Unicode `NFKD` diacritic stripping matches accented names cleanly (`Adébáyọ̀ Ògúnlésì` ↔ `Adebayo Ogunlesi`).
- **S7 — Strict Input Caps:** Pydantic max lengths (`raw_alert_text <= 4000`, `manual_reference <= 100`, `clarification_hint <= 200`) return HTTP `422`.
- **S8 — PIN Storage & Session Binding:** Because `sprite service register` has no documented `--secret-env` CLI flag, the PIN is stored in a `0600` file on the persistent disk (`/home/sprite/data/.attendant_pin`, outside git and verified absent from `sprite get alertcheck`). Session cookies embed an HMAC fingerprint of the current PIN so rotating the PIN immediately invalidates all existing sessions.

---

## Honest Limits

1. **Paystack-routed flows only:** AlertCheck verifies payments flowing through Paystack (Payment Pages, Pay with Transfer, Dedicated Virtual Accounts). It does **not** verify direct bank transfers sent to a merchant's personal bank account outside Paystack.
2. **Cold-start wake latency:** The Sprite auto-suspends when idle to stay $0 at rest. The first request after idle wakes the Sprite (empirically measured up to `18.8s` on cold wake; `~0.9s–4.6s` once warm).
3. **Secondary vs. strongest identity clues:** A forwarded alert's name/email is a secondary clue; a Paystack reference (`T…`) or the sender bank account's last 3 digits are stronger checks.
4. **Account last-3 collision bound:** Matching the last 3 digits of `sender_bank_account_number` carries a 1-in-1,000 collision probability, mitigated by requiring exact integer-kobo amount + tight freshness window + a unique unused Paystack candidate.
5. **Paystack Test Mode shared payer fields:** In Test Mode, Paystack populates `authorization.sender_name: "TEST PAYER"` and `sender_bank_account_number: "XXXXXXX890"` across test bank transfers.
6. **Paystack restricted-key read scope:** `GET /balance` and `GET /customer` returned `200` even after minting a new `transactions:read`-only restricted key, while `POST /transaction/initialize` returned `403` upstream (see [`SECURITY_PROBE.md`](SECURITY_PROBE.md)).
7. **Throttle client-IP source:** Configured with `CLIENT_IP_SOURCE=xff-rightmost`, empirically verified behind Fly's edge proxy to reflect the real client IP and resist spoofed leftmost `X-Forwarded-For` values.
8. **PIN storage & single shared PIN:** Stored in `/home/sprite/data/.attendant_pin` (`0600`, out of service manifest and git) rather than a control-plane secret env flag. Using one shared counter PIN means individual checks are not attributed to specific staff members across shift handoffs.
9. **Demo transaction already claimed:** Initial test transaction `T843408259044881` (`₦5,000`, `Ada Obi`) is already claimed in `/home/sprite/data/alertcheck.db` (so checking it demonstrates `ALREADY USED`). Complete a fresh test payment at [https://paystack.shop/pay/stsrdlh9fa](https://paystack.shop/pay/stsrdlh9fa) for a live `PAID` run.
10. **Checkpoints inside Sprite Automations:** Calling `sprite-env checkpoint create` from *inside* a Sprite Automation `exec` callback returns HTTP `409 sprite_operation_in_progress` because the Sprites control plane holds the Sprite operation lock while executing the automation. Accordingly, the nightly `shift-close` cron runs `scripts/close_shift.py --no-checkpoint` (reconciling Paystack into SQLite WAL cleanly), while manual CLI (`python scripts/close_shift.py`) and UI **Close Shift & Checkpoint** invocations create immutable Sprite checkpoints in ~1s.

---

## Local Development, Tests & Verification Receipts

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip install -r requirements-dev.txt
.venv/bin/pytest -v                             # 48 passed (local Python 3.12 & Sprite Python 3.14)
```

- **Fail-closed outside a Sprite:** Running `uvicorn app.main:app` locally works for UI preview and unit tests, but because `http://sprite.internal/v1/gateway/list` is unreachable outside a Fly.io Sprite, live `/api/verify` requests fail closed with HTTP `503` (`"Could not reach Paystack — do not hand over goods."`).
- **Dev-only Playwright render check:** [`scripts/render_check.py`](scripts/render_check.py) verifies the live public URL at `375×812` and `1440×900` (using Playwright installed only in the local `.venv`, not in `requirements*.txt`). Outputs and full-page screenshots are committed in [`evidence/m3/render_check.json`](evidence/m3/render_check.json) and [`evidence/m3/screens/`](evidence/m3/screens/).

### Evidence Index
- [`SECURITY_PROBE.md`](SECURITY_PROBE.md) & [`evidence/security/`](evidence/security/) — 3-run empirical Paystack scope + write probe + zero-key leak check
- [`evidence/m3/pytest_local.txt`](evidence/m3/pytest_local.txt) & [`evidence/m3/pytest_sprite.txt`](evidence/m3/pytest_sprite.txt) — 48/48 passing locally and on Sprite Python 3.14.8
- [`evidence/m3/throttle_checks.txt`](evidence/m3/throttle_checks.txt) — Live spoof-header + rotating-XFF `429` proof
- [`evidence/m3/close_shift_manual.json`](evidence/m3/close_shift_manual.json) & [`evidence/m3/automation.txt`](evidence/m3/automation.txt) — Live shift close, immutable checkpoint `shift-2026-12-30-232031`, and nightly `shift-close` automation proof
- [`evidence/m3/smoke_01_wrong_pin.json`](evidence/m3/smoke_01_wrong_pin.json) … [`evidence/m3/smoke_11_proof.json`](evidence/m3/smoke_11_proof.json) — 11 live M3 end-to-end receipts (including S4 injection-with-matching-name block and verify-enrichment last-3-digits `890` match)
- [`evidence/m3/public_checks.txt`](evidence/m3/public_checks.txt) & [`evidence/m3/screens/`](evidence/m3/screens/) — Public HTTPS checks & `375px` / `1440px` Playwright screenshots
