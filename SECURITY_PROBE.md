# AlertCheck — Phase 0 Live Security & Gateway Probe

- **Date:** 2026-12-29 (`2026-12-29T06:04:20Z`)
- **Sprite:** `alertcheck` (org `ogba-james`)
- **Method:** Executed [`scripts/phase0_probe.sh`](scripts/phase0_probe.sh) inside the live `alertcheck` Sprite over SSH, discovering connectors dynamically via `sprite-env connectors find` and `GET http://sprite.internal/v1/gateway/list`, and calling the Sprites 2 gateway with **zero Authorization headers**.
- **Sanitized Evidence Directory:** [`evidence/phase0/`](evidence/phase0/)

## Discovered Connector Endpoints (Dynamic — No Hardcoded Fallback Used)
- **Paystack (`custom_api`):** `http://sprite.internal/v1/gateway/custom_api/9bKNjXnE4Whg6wextAY6dA`
- **Google Gemini (`gemini`):** `http://sprite.internal/v1/gateway/gemini/dggsAlt5WrESizCNarip8Q`

## Live Probe Results

| Probe | HTTP Code | Who Answered | Message / Observed Result | `x-sprites-request-id` |
| --- | --- | --- | --- | --- |
| `GET http://sprite.internal/v1/gateway/list` | `200` | Sprites gateway | Returned connector catalog + 2 attached connections (`custom_api` Paystack, `gemini` Google Gemini) | `—` |
| `GET {PAYSTACK}/transaction?perPage=20&page=1` | `200` | Paystack (via gateway) | `"Transactions retrieved"` (`data: []`, `meta.total: 0`) | `—` |
| `GET {PAYSTACK}/transaction/verify/{ref}` | `Pending` | `—` | Not run: account has 0 transactions and user-supplied ref was placeholder `[PASTE_YOUR_PAYSTACK_TEST_REF_HERE]` | `—` |
| `POST {PAYSTACK}/transaction/initialize` (`{"email":"probe@example.com","amount":10000}`) | `403` | Paystack (upstream restricted key) | `"This restricted key is not permitted to perform this action"` | `GPWkSEXHBu1B2q4hexAK` |
| `POST {PAYSTACK}/transaction` (`{}`) | `404` | Paystack / Cloudflare upstream | *(empty body — route does not exist on Paystack API)* | `GPWkSF27Y63WrSIDZ7kE` |
| `GET {PAYSTACK}/customer?perPage=1` | `200` | Paystack (via gateway) | `"Customers retrieved"` (`data: []`, `meta.total: 0`) | `GPWkSGr105Wyfr7lHUQF` |
| `GET {PAYSTACK}/balance` | `200` | Paystack (via gateway) | `"Balances retrieved"` (`[{"currency":"NGN","balance":0}]`) | `GPWkSHqlIidRyJoJ1P0H` |
| `GET {GEMINI}/v1beta/models` | `200` | Google Gemini (via gateway) | 50 models returned | `—` |
| `POST {GEMINI}/v1beta/models/gemini-3.5-flash-lite:generateContent` | `200` | Google Gemini (via gateway) | Returned structured JSON `{"ok": true}` (`finishReason: "STOP"`) | `—` |

## Secret Leak Check (Inside Sprite)
Recorded in [`evidence/phase0/secret_leak_check.json`](evidence/phase0/secret_leak_check.json):
- Environment variable names matching secret/provider keywords (`paystack`, `gemini`, `google_api`, `api_key`, `secret`, or Paystack key prefixes): **0**
- Environment variable values containing Paystack secret-key prefixes (test or live): **0**
- `$HOME` dotfile matches for Paystack secret-key prefixes (test or live): **0**
- **Result:** `0 / 0 / 0` — zero Paystack or Gemini credentials exist inside the Sprite environment or filesystem.

## Honest Security Conclusions
1. **Gateway is NOT read-only by HTTP method:** The Sprites 2 `custom_api` gateway forwarded all tested methods (`GET` and `POST`) upstream; every Paystack probe returned Paystack/Cloudflare upstream headers (`server: cloudflare`, `x-amzn-requestid`, `cf-ray`). Do **not** label the gateway connector "read-only".
2. **Write probe rejected upstream by Paystack's restricted key:** `POST /transaction/initialize` returned HTTP `403` directly from Paystack with `"This restricted key is not permitted to perform this action"`.
3. **`POST /transaction` is NOT write-protection evidence:** It returned HTTP `404` with an empty body because Paystack has no `POST /transaction` route.
4. **Broader read scope than expected (Owner Action Recommended):** Both `GET /customer?perPage=1` (`200`) and `GET /balance` (`200`) succeeded. Neither the Sprites connector nor the Paystack restricted key limits reads strictly to `/transaction` paths. This contradicts the expected `transactions:read`-only scope. The merchant/owner should consider tightening the restricted key in the Paystack dashboard to remove Customer and Balance read permissions if they are not required.
5. **Accurate Security Guarantee Statement:**
   > **Zero-key credential isolation (the Paystack secret never enters the Sprite) + Paystack restricted-key permissions (the write probe was rejected upstream).**
   
   Do **not** claim "read-only connector" or "endpoint path scoping".

## Gemini Connector Note
- `models/gemini-2.5-flash` returned HTTP `404` (`NOT_FOUND`: retired for new users; upstream recommends `models/gemini-3.5-flash-lite`).
- `models/gemini-3.5-flash-lite` succeeded with HTTP `200` and returned valid JSON (`{"ok": true}`) when called with `generationConfig.responseMimeType: "application/json"`.

## Open Item
- `GET /transaction/verify/{ref}`, `data.domain` confirmation (`"test"` vs `"live"`), and live sender-field inspection are **pending** until at least one real Paystack Test Mode payment exists on the account and `scripts/phase0_probe.sh <REF>` is re-run.
