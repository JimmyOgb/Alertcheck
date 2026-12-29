# AlertCheck — Live Security & Gateway Probe

- **Latest Probe:** `2026-12-29T18:12:27Z` (via [`scripts/security_probe.sh`](scripts/security_probe.sh))
- **Sprite:** `alertcheck` (org `ogba-james`)
- **Method:** Dynamically discovered Paystack connector via `sprite-env connectors find https://api.paystack.co` and `GET http://sprite.internal/v1/gateway/list`, calling the Sprites 2 gateway with **zero Authorization headers**.
- **Observed Paystack Domain:** `data.domain == "test"`
- **Evidence:** [`evidence/security/`](evidence/security/) and [`evidence/phase0/`](evidence/phase0/)

## Discovered Connector Endpoints (Dynamic — No Hardcoded Fallback Used)
- **Paystack (`custom_api`):** `http://sprite.internal/v1/gateway/custom_api/9bKNjXnE4Whg6wextAY6dA`
- **Google Gemini (`gemini`):** `http://sprite.internal/v1/gateway/gemini/dggsAlt5WrESizCNarip8Q`

## Latest Live Probe Results (`2026-12-29T18:12:27Z`)

| Probe | HTTP Code | Who Answered | Message / Observed Result | `x-sprites-request-id` |
| --- | --- | --- | --- | --- |
| `GET {PAYSTACK}/transaction?perPage=1` | `200` | Paystack (via gateway) | `"Transactions retrieved"` | `GPXMBIVo1ONQAC5H6H8F` |
| `GET {PAYSTACK}/transaction/verify/T843408259044881` | `200` | Paystack (via gateway) | Verification endpoint reachable (`domain: "test"`) | `GPXMBJUb6cD-VnJEJ3kJ` |
| `GET {PAYSTACK}/balance` | `200` | Paystack (via gateway) | `"Balances retrieved"` | `GPXMBKSvOsNg3w4IKlcI` |
| `GET {PAYSTACK}/customer?perPage=1` | `200` | Paystack (via gateway) | `"Customers retrieved"` | `GPXMBLdL1G5P14RH6PcF` |
| `POST {PAYSTACK}/transaction/initialize` (`{"email":"probe@example.com","amount":10000}`) | `403` | Paystack (upstream restricted key) | `"This restricted key is not permitted to perform this action"` | `GPXMBMedOJA7BTKs1cMB` |
| `POST {PAYSTACK}/transaction` (`{}`) | `404` | Paystack / Cloudflare upstream | *(empty body — route does not exist on Paystack API)* | `GPXMBNmMy3ZXbEJEKBIJ` |

## 3-Run Probe History

| Probe | Run 1 (`f281741`, `06:04Z`, initial key, 0 txs) | Run 2 (`c7a9b9e`, `06:32Z`, edited key, 1 tx) | Run 3 (`18:12Z`, newly minted `transactions:read` key) |
| --- | --- | --- | --- |
| `GET /transaction` | `200` (0 txs) | `200` (1 tx, `test`) | `200` |
| `GET /transaction/verify/T843408259044881` | *Pending* | `200` | `200` |
| `GET /balance` | `200` | `200` | `200` |
| `GET /customer?perPage=1` | `200` | `200` | `200` |
| `POST /transaction/initialize` | `403` (Paystack) | `403` (Paystack) | `403` (Paystack) |
| `POST /transaction` | `404` (upstream) | `404` (upstream) | `404` (upstream) |
| Sprite Env Leak Count | `0` | `0` | `0` |

## Secret Leak Check (Inside Sprite)
- Environment variable names matching secret/provider keywords (`paystack`, `gemini`, `google_api`, `api_key`, `secret`, or Paystack key prefixes): **0**
- Environment variable values containing Paystack secret-key prefixes (test or live): **0**
- `$HOME` dotfile matches for Paystack secret-key prefixes (test or live, from Phase 0): **0**

## Honest Security Conclusions
1. **Zero-key credential isolation:** Neither the Paystack secret key nor the Gemini API key exists anywhere inside the Sprite environment, filesystem, or git repository. All upstream calls pass through the Sprites 2 gateway without Authorization headers.
2. **Gateway is NOT read-only by HTTP method:** Every Paystack probe reached Paystack upstream (`server: cloudflare`, `x-amzn-requestid`, Paystack JSON error/response shapes). Do **not** label the gateway connector "read-only by method".
3. **Write probe rejected upstream (`403`):** `POST /transaction/initialize` was rejected with HTTP `403` directly by Paystack's restricted key (`"This restricted key is not permitted to perform this action"`).
4. **`POST /transaction` (`404`) is NOT write-blocking evidence:** Paystack has no `POST /transaction` route.
5. **Plain statement on `GET /balance` and `GET /customer`:** Even after minting a brand-new Paystack restricted key with only `transactions:read` enabled and updating connector `9bKNjXnE4Whg6wextAY6dA`, Paystack upstream **still returned HTTP `200`** for both `GET /balance` and `GET /customer?perPage=1`. We therefore do **not** claim that Balance or Customer reads are blocked by Paystack on this key; we state honestly what was observed.
6. **Accurate Security Guarantee Wording:**
   > **Zero-key credential isolation + Paystack restricted-key scope (writes rejected upstream with HTTP `403` by Paystack, not by the Sprites gateway).**

## Gemini Connector Note
- `models/gemini-2.5-flash` returned HTTP `404` (`NOT_FOUND`: retired for new users).
- `models/gemini-3.5-flash-lite` succeeded with HTTP `200` and structured JSON output (`responseMimeType: "application/json"`).
