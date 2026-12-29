# AlertCheck — Phase 0 Live Security & Gateway Probe

- **Date:** 2026-12-29 (`2026-12-29T06:32:12Z`)
- **Sprite:** `alertcheck` (org `ogba-james`)
- **Method:** Executed [`scripts/phase0_probe.sh`](scripts/phase0_probe.sh) with live Paystack Test Mode reference `T843408259044881` inside the `alertcheck` Sprite over SSH, discovering connectors dynamically via `sprite-env connectors find` and `GET http://sprite.internal/v1/gateway/list`, and calling the Sprites 2 gateway with **zero Authorization headers**.
- **Observed Paystack Domain:** `data.domain == "test"`
- **Sanitized Evidence Directory:** [`evidence/phase0/`](evidence/phase0/)

## Discovered Connector Endpoints (Dynamic — No Hardcoded Fallback Used)
- **Paystack (`custom_api`):** `http://sprite.internal/v1/gateway/custom_api/9bKNjXnE4Whg6wextAY6dA`
- **Google Gemini (`gemini`):** `http://sprite.internal/v1/gateway/gemini/dggsAlt5WrESizCNarip8Q`

## Live Probe Results (2026-12-29T06:32:12Z)

| Probe | HTTP Code | Who Answered | Message / Observed Result | `x-sprites-request-id` |
| --- | --- | --- | --- | --- |
| `GET http://sprite.internal/v1/gateway/list` | `200` | Sprites gateway | Returned connector catalog + 2 attached connections (`custom_api` Paystack, `gemini` Google Gemini) | `—` |
| `GET {PAYSTACK}/transaction?perPage=20&page=1` | `200` | Paystack (via gateway) | `"Transactions retrieved"` (`1` success tx, `amount: 500000`, `currency: "NGN"`, `domain: "test"`, `channel: "bank_transfer"`) | `—` |
| `GET {PAYSTACK}/transaction/verify/T843408259044881` | `200` | Paystack (via gateway) | `"Verification successful"` (`status: "success"`, `amount: 500000`, `domain: "test"`, `customer.email` + `first_name` + `last_name` populated) | `—` |
| `POST {PAYSTACK}/transaction/initialize` (`{"email":"probe@example.com","amount":10000}`) | `403` | Paystack (upstream restricted key) | `"This restricted key is not permitted to perform this action"` | `GPWlzVzXfoBBKJfpPnEF` |
| `POST {PAYSTACK}/transaction` (`{}`) | `404` | Paystack / Cloudflare upstream | *(empty body — route does not exist on Paystack API)* | `GPWlzXR3JsbHUazpPpIF` |
| `GET {PAYSTACK}/customer?perPage=1` | `200` | Paystack (via gateway) | `"Customers retrieved"` (`total: 1`, `domain: "test"`) | `GPWlzZAqPwT_hMxAqG8B` |
| `GET {PAYSTACK}/balance` | `200` | Paystack (via gateway) | `"Balances retrieved"` (`[{"currency":"NGN","balance":500000}]`) | `GPWlzaCC6PUoj7i6bTkG` |
| `GET {GEMINI}/v1beta/models` | `200` | Google Gemini (via gateway) | 50 models returned | `—` |
| `POST {GEMINI}/v1beta/models/gemini-3.5-flash-lite:generateContent` | `200` | Google Gemini (via gateway) | Returned structured JSON `{"ok": true}` (`finishReason: "STOP"`) | `—` |

## Before vs. After Key Tightening
- **Before (commit `f281741`, `2026-12-29T06:04:20Z`):** `POST /transaction/initialize` -> `403` (Paystack); `GET /customer?perPage=1` -> `200`; `GET /balance` -> `200`; `GET /transaction` -> `200` (0 transactions).
- **After (`2026-12-29T06:32:12Z`, following dashboard edit to `transactions:read` only):** `POST /transaction/initialize` -> **`403`** (Paystack); `GET /transaction` and `GET /transaction/verify/T843408259044881` -> **`200`**; however, **`GET /customer?perPage=1` (`200`) and `GET /balance` (`200`) still returned HTTP 200** from Paystack upstream.
- Because `GET /customer` and `GET /balance` still returned `200` in the live probe, we do **not** claim that Customer or Balance reads are currently blocked (Paystack may either require rotating/re-attaching a new restricted key or include those reads implicitly in Test Mode).

## Secret Leak Check (Inside Sprite)
Recorded in [`evidence/phase0/secret_leak_check.json`](evidence/phase0/secret_leak_check.json):
- Environment variable names matching secret/provider keywords (`paystack`, `gemini`, `google_api`, `api_key`, `secret`, or Paystack key prefixes): **0**
- Environment variable values containing Paystack secret-key prefixes (test or live): **0**
- `$HOME` dotfile matches for Paystack secret-key prefixes (test or live): **0**
- **Result:** `0 / 0 / 0` — zero Paystack or Gemini credentials exist inside the Sprite environment or filesystem.

## Honest Security Conclusions
1. **Gateway is NOT read-only by HTTP method:** The Sprites 2 `custom_api` gateway forwarded all tested methods (`GET` and `POST`) upstream; every Paystack response carried Paystack/Cloudflare upstream headers (`server: cloudflare`, `x-amzn-requestid`, `cf-ray`). Do **not** label the gateway connector "read-only by method".
2. **Write probe rejected upstream by Paystack's restricted key:** `POST /transaction/initialize` returned HTTP `403` directly from Paystack with `"This restricted key is not permitted to perform this action"`.
3. **`POST /transaction` is NOT write-protection evidence:** It returned HTTP `404` with an empty body because Paystack has no `POST /transaction` route.
4. **Read scope observation:** `transactions:read` permits transaction GET endpoints (`/transaction`, `/transaction/verify/{ref}`), which is expected; in addition, `GET /customer` and `GET /balance` also returned `200` during this probe.
5. **Accurate Security Guarantee Statement:**
   > **Zero-key credential isolation (the Paystack secret never enters the Sprite) + Paystack restricted-key permissions (the `POST /transaction/initialize` write probe was rejected with HTTP `403` upstream).**
   
   Do **not** claim "read-only connector" or "endpoint path scoping", and do **not** claim `/customer` or `/balance` are blocked until a live re-probe empirically returns `403` on those routes.

## Gemini Connector Note
- `models/gemini-2.5-flash` returned HTTP `404` (`NOT_FOUND`: retired for new users; upstream recommends `models/gemini-3.5-flash-lite`).
- `models/gemini-3.5-flash-lite` succeeded with HTTP `200` and returned valid JSON (`{"ok": true}`) when called with `generationConfig.responseMimeType: "application/json"`.
